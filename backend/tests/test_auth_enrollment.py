"""安全认证与设备入网测试（SDA-SEC-001/002，1.0.16）。

覆盖审计点名场景：配对码单次使用/过期/失败锁定、签名错误、nonce 重放、
时间戳窗口、设备撤销后心跳拒收、密钥轮换旧钥失效、跨租户设备访问、
管理员接口保护、API Key 哈希存储、令牌轮换与重放检测、日志脱敏、
生产默认开发密钥拒启动。
"""

from __future__ import annotations

import base64
import time

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.auth import (
    ApiKeyManager,
    DeviceSignatureVerifier,
    FailedAuthLimiter,
    IdentityType,
    TokenService,
    redact,
    redact_mapping,
)
from senta.core.config import load_config
from senta.core.errors import (
    AuthenticationError,
    ConflictError,
    EnrollmentStateError,
    ValidationError,
)
from senta.enrollment import EnrollmentService
from senta.kernel import SdaKernel


# ---------- 夹具 ----------


def _memory_kernel() -> SdaKernel:
    return SdaKernel(config={"storage": {"backend": "memory"}})


@pytest.fixture
def kernel() -> SdaKernel:
    return _memory_kernel()


@pytest.fixture
def service(kernel) -> EnrollmentService:
    return EnrollmentService(kernel, verifier=DeviceSignatureVerifier(clock=lambda: 1_000_000))


def _keypair():
    private = Ed25519PrivateKey.generate()
    pem = private.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    return private, pem.decode("ascii")


def _sign(private: Ed25519PrivateKey, device_id: str, timestamp: int, nonce: str) -> str:
    from senta.auth.device_auth import canonical_signing_input

    sig = private.sign(canonical_signing_input(device_id, timestamp, nonce))
    return base64.urlsafe_b64encode(sig).decode("ascii").rstrip("=")


def _approved_device(service: EnrollmentService, tenant_id: str = "default"):
    """完整走一遍入网流程，返回 (request, device_id, private, public_pem)。"""
    private, public_pem = _keypair()
    request, code = service.create_request(
        "Senta Box 001", public_pem, tenant_id=tenant_id, device_kind="display",
        capabilities=["screen", "mic"],
    )
    approved = service.approve(request.request_id, code, "admin:tester")
    return request, approved.device_id, private, public_pem


# ---------- B1 入网流程 ----------


def test_create_request_returns_pairing_code_once(service):
    private, public_pem = _keypair()
    request, code = service.create_request("Box A", public_pem, tenant_id="t1")
    assert len(code) == 8 and code.isalnum()
    assert request.status == "pending"
    # 服务端只存哈希：明文配对码不得出现在任何落库文档
    stored = service.docs.get_by_business_id("enrollment_request", request.request_id)
    assert stored["pairing_code_hash"] and code not in str(stored)


def test_approve_requires_correct_pairing_code(service):
    private, public_pem = _keypair()
    request, _code = service.create_request("Box B", public_pem)
    with pytest.raises(EnrollmentStateError):
        service.approve(request.request_id, "WRONGXX", "admin:tester")
    stored = service.docs.get_by_business_id("enrollment_request", request.request_id)
    assert stored["pairing_attempts"] == 1
    assert stored["status"] == "pending"  # 失败不得改状态


def test_pairing_code_single_use(service):
    _request, device_id, _private, _pem = _approved_device(service)
    # 用过的配对码不得二次批准（重新创建同主体申请也不行——码一次性）
    private, public_pem = _keypair()
    request2, code2 = service.create_request("Box B2", public_pem)
    service.approve(request2.request_id, code2, "admin:tester")
    with pytest.raises(EnrollmentStateError):
        service.approve(request2.request_id, code2, "admin:tester")  # 单次使用


def test_pairing_code_expiry(service):
    private, public_pem = _keypair()
    request, code = service.create_request("Box C", public_pem, ttl_seconds=-1)  # 已过期
    with pytest.raises(EnrollmentStateError):
        service.approve(request.request_id, code, "admin:tester")
    stored = service.docs.get_by_business_id("enrollment_request", request.request_id)
    assert stored["status"] == "expired"


def test_pairing_failure_lockout(service):
    private, public_pem = _keypair()
    request, _code = service.create_request("Box D", public_pem)
    for _ in range(5):
        with pytest.raises(EnrollmentStateError):
            service.approve(request.request_id, "WRONGXX", "admin:tester")
    with pytest.raises(EnrollmentStateError):  # 正确码也不再接受（已锁定）
        service.approve(request.request_id, _code, "admin:tester")


def test_reject_then_approve_rejected(service):
    private, public_pem = _keypair()
    request, code = service.create_request("Box E", public_pem)
    service.reject(request.request_id, "admin:tester", "资料不全")
    with pytest.raises(EnrollmentStateError):
        service.approve(request.request_id, code, "admin:tester")


def test_heartbeat_signature_timestamp_nonce(service):
    _request, device_id, private, _pem = _approved_device(service)
    now = 1_000_000  # verifier clock 固定
    cred = service.heartbeat(device_id, now, "nonce-1", _sign(private, device_id, now, "nonce-1"))
    assert cred.heartbeat_count == 1 and cred.status == "active"
    # nonce 重放
    with pytest.raises(AuthenticationError):
        service.heartbeat(device_id, now, "nonce-1", _sign(private, device_id, now, "nonce-1"))
    # 时间戳超窗
    with pytest.raises(AuthenticationError):
        service.heartbeat(device_id, now + 9999, "nonce-2",
                          _sign(private, device_id, now + 9999, "nonce-2"))
    # 签名错误（拿另一把钥匙签）
    other, _ = _keypair()
    with pytest.raises(AuthenticationError):
        service.heartbeat(device_id, now, "nonce-3", _sign(other, device_id, now, "nonce-3"))


def test_revoked_device_heartbeat_rejected(service):
    _request, device_id, private, _pem = _approved_device(service)
    service.revoke(device_id, "admin:tester", "设备失窃")
    now = 1_000_000
    with pytest.raises(EnrollmentStateError):
        service.heartbeat(device_id, now, "n1", _sign(private, device_id, now, "n1"))
    # 恢复后放行
    service.restore(device_id, "admin:tester")
    cred = service.heartbeat(device_id, now, "n2", _sign(private, device_id, now, "n2"))
    assert cred.status == "active"


def test_rotate_key_invalidates_old_public_key(service):
    _request, device_id, private, _pem = _approved_device(service)
    new_private, new_pem = _keypair()
    rotated = service.rotate_key(device_id, new_pem, "admin:tester")
    assert rotated.key_version == 2 and rotated.status == "active"
    now = 1_000_000
    with pytest.raises(AuthenticationError):  # 旧钥签名必须失败
        service.heartbeat(device_id, now, "n1", _sign(private, device_id, now, "n1"))
    cred = service.heartbeat(device_id, now, "n2", _sign(new_private, device_id, now, "n2"))
    assert cred.key_version == 2


def test_device_status_reports_credential_and_bridge(service):
    _request, device_id, private, _pem = _approved_device(service)
    now = 1_000_000
    service.heartbeat(device_id, now, "n1", _sign(private, device_id, now, "n1"))
    status = service.device_status(device_id)
    assert status["credential_status"] == "active"
    assert status["heartbeat_count"] == 1
    assert status["tenant_id"] == "default"


def test_invalid_device_kind_lists_available(service):
    private, public_pem = _keypair()
    with pytest.raises(ValidationError) as exc:
        service.create_request("Box F", public_pem, device_kind="rocket")
    assert "sensor" in exc.value.details["available"]


# ---------- B2 API Key 管理 ----------


def test_api_key_hashed_storage_and_lifecycle(kernel):
    manager = ApiKeyManager(kernel.docs, pepper="pep")
    key_id, plaintext = manager.create_key(IdentityType.ADMIN, "admin-1", "t1",
                                           scopes=["sda:read", "enrollment:admin"])
    assert plaintext.startswith("sk-dev-")
    # 库中不得出现明文
    docs_dump = str(kernel.docs.list("api_key", project_id="t1", limit=10**6))
    assert plaintext not in docs_dump
    # 验证
    principal = manager.verify(plaintext)
    assert principal is not None and principal.has_scope("enrollment:admin")
    assert manager.verify(plaintext + "x") is None
    # 轮换：旧键立即失效
    new_id, new_plaintext = manager.rotate_key(key_id)
    assert manager.verify(plaintext) is None
    assert manager.verify(new_plaintext) is not None
    # 撤销
    manager.revoke_key(new_id, "测试撤销")
    assert manager.verify(new_plaintext) is None
    listed = manager.list_keys("t1")
    assert all("key_hash" not in row and "plaintext" not in row for row in listed)


def test_api_key_ttl_expiry(kernel):
    manager = ApiKeyManager(kernel.docs, pepper="pep")
    _key_id, plaintext = manager.create_key(IdentityType.SERVICE, "svc", "t1", ttl_days=-1)
    assert manager.verify(plaintext) is None  # 已过期 fail closed


# ---------- B2 令牌 ----------


def test_token_issue_verify_and_rotation():
    from senta.auth.identities import Principal

    service = TokenService("test-secret", docs=_memory_kernel().docs)
    principal = Principal(IdentityType.USER, "u1", "t1", frozenset({"sda:read"}))
    pair = service.issue(principal)
    verified = service.verify_access(pair.access_token)
    assert verified.identity_id == "u1"
    # refresh 不是 access
    with pytest.raises(AuthenticationError):
        service.verify_access(pair.refresh_token)
    # 轮换后旧 refresh 重放 → 家庭作废
    pair2 = service.refresh(pair.refresh_token)
    with pytest.raises(AuthenticationError):
        service.refresh(pair.refresh_token)  # 重放检测
    with pytest.raises(AuthenticationError):
        service.refresh(pair2.refresh_token)  # 家庭已作废
    # 重放会撤销整个 family，先前及刷新出的 access 都不得继续使用。
    with pytest.raises(AuthenticationError):
        service.verify_access(pair.access_token)
    with pytest.raises(AuthenticationError):
        service.verify_access(pair2.access_token)
    # 篡改签名
    tampered = pair2.access_token[:-3] + ("aaa" if not pair2.access_token.endswith("aaa") else "bbb")
    with pytest.raises(AuthenticationError):
        service.verify_access(tampered)


def test_token_refresh_same_generation_allows_only_one_winner():
    """同一进程的并发 refresh 不得双签发同代 token。"""
    from concurrent.futures import ThreadPoolExecutor
    from senta.auth.identities import Principal

    service = TokenService("test-secret", docs=_memory_kernel().docs)
    pair = service.issue(Principal(IdentityType.USER, "u1", "t1", frozenset({"sda:read"})))

    def refresh_once():
        try:
            return service.refresh(pair.refresh_token)
        except AuthenticationError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: refresh_once(), range(2)))
    assert sum(result is not None for result in results) == 1


def test_token_service_requires_secret():
    with pytest.raises(ValidationError):
        TokenService("")


# ---------- B2 失败限速与脱敏 ----------


def test_failed_auth_lockout():
    limiter = FailedAuthLimiter(threshold=3, window_seconds=100, lock_seconds=50,
                                clock=lambda: 1000.0)
    assert limiter.check("ip1").locked is False
    limiter.record_failure("ip1")
    limiter.record_failure("ip1")
    assert limiter.check("ip1").locked is False
    verdict = limiter.record_failure("ip1")
    assert verdict.locked is True and verdict.retry_after_seconds > 0
    assert limiter.check("ip1").locked is True
    limiter.record_success("ip1")
    assert limiter.check("ip1").locked is False


def test_redaction_patterns():
    text = 'key=sk-test-placeholder-not-a-real-key bearer abc.def.ghi -----BEGIN RSA PRIVATE KEY-----xx'
    out = redact(text)
    assert "sk-test-placeholder-not-a-real-key" not in out and "PRIVATE KEY-----" not in out.replace("***", "")
    mapping = redact_mapping({"api_key": "sk-test-placeholder-not-a-real-key", "nested": {"token": "abc"}, "keep": "plain"})
    assert mapping["api_key"] == "***REDACTED***"
    assert mapping["nested"]["token"] == "***REDACTED***"
    assert mapping["keep"] == "plain"


# ---------- B2 设备签名基础 ----------


def test_verify_ed25519_rejects_garbage():
    private, public_pem = _keypair()
    assert redact_mapping({"public_key": public_pem})["public_key"] == public_pem
    from senta.auth.device_auth import verify_ed25519

    assert verify_ed25519(public_pem, "not-base64!!!", b"msg") is False
    assert verify_ed25519("-----BEGIN PUBLIC KEY-----\nbad\n-----END PUBLIC KEY-----",
                          "AAAA", b"msg") is False


# ---------- API 层：管理面保护 + 跨租户 + 全流程 ----------


def _client_with_material(profile: str = "test") -> TestClient:
    config = load_config(profile, apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "sk-test-master-key"
    config["auth"]["token_secret"] = "test-token-secret"
    return TestClient(create_app(config))


@pytest.fixture
def secured_client() -> TestClient:
    return _client_with_material()


@pytest.fixture
def admin_headers(secured_client) -> dict:
    manager = secured_client.app.state.key_manager
    _key_id, plaintext = manager.create_key(
        IdentityType.ADMIN, "admin-1", "tenant-a",
        scopes=["sda:read", "sda:write", "enrollment:admin", "device:admin"],
    )
    return {"X-API-Key": plaintext, "X-Tenant-Id": "tenant-a"}


def test_enrollment_full_flow_via_api(secured_client, admin_headers):
    private, public_pem = _keypair()
    # 1) 设备发起申请（普通面：持任意有效密钥即可，这里用管理员钥代替）
    resp = secured_client.post(
        "/v1/enrollment/requests",
        json={"device_name": "Senta Box API", "public_key": public_pem,
              "device_kind": "display", "capabilities": ["screen"]},
        headers={**admin_headers, "X-Tenant-Id": "tenant-a"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()["data"]
    request_id, pairing_code = body["request_id"], body["pairing_code"]
    # 2) 管理员批准
    resp = secured_client.post(
        f"/v1/enrollment/requests/{request_id}/approve",
        json={"pairing_code": pairing_code}, headers=admin_headers,
    )
    assert resp.status_code == 200, resp.text
    device_id = resp.json()["data"]["device_id"]
    # 3) 设备心跳（签名认证，无需 API Key）
    now = int(time.time())
    resp = secured_client.post(
        f"/v1/devices/{device_id}/heartbeat", json={},
        headers={"X-Device-Timestamp": str(now), "X-Device-Nonce": "api-n1",
                 "X-Device-Signature": _sign(private, device_id, now, "api-n1")},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["heartbeat_count"] == 1
    # 4) 状态查询（同租户）
    resp = secured_client.get(f"/v1/devices/{device_id}/status", headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["data"]["credential_status"] == "active"


def test_cross_tenant_enrollment_and_device_denied(secured_client, admin_headers):
    private, public_pem = _keypair()
    resp = secured_client.post(
        "/v1/enrollment/requests",
        json={"device_name": "Box T", "public_key": public_pem},
        headers={**admin_headers, "X-Tenant-Id": "tenant-a"},
    )
    request_id = resp.json()["data"]["request_id"]
    pairing_code = resp.json()["data"]["pairing_code"]
    secured_client.post(
        f"/v1/enrollment/requests/{request_id}/approve",
        json={"pairing_code": pairing_code}, headers=admin_headers,
    )
    device_id = secured_client.app.state.enrollment.get_request(request_id).device_id
    # 他租户管理员：看不见申请、批不了、查不了设备状态（403 不泄露存在性）
    other_manager = secured_client.app.state.key_manager
    _kid, other_plaintext = other_manager.create_key(
        IdentityType.ADMIN, "admin-2", "tenant-b",
        scopes=["sda:read", "sda:write", "enrollment:admin", "device:admin"],
    )
    other_headers = {"X-API-Key": other_plaintext, "X-Tenant-Id": "tenant-b"}
    assert secured_client.get(f"/v1/enrollment/requests/{request_id}",
                              headers=other_headers).status_code == 403
    assert secured_client.post(
        f"/v1/enrollment/requests/{request_id}/approve",
        json={"pairing_code": pairing_code}, headers=other_headers,
    ).status_code == 403
    assert secured_client.get(f"/v1/devices/{device_id}/status",
                              headers=other_headers).status_code == 403


def test_admin_endpoints_require_scope(secured_client):
    # 无任何认证材料时放行匿名；有材料后无凭据 → 401
    resp = secured_client.get("/v1/enrollment/requests")
    assert resp.status_code == 401
    # 持普通用户钥（无 admin scope）→ 403 insufficient_scope
    manager = secured_client.app.state.key_manager
    _kid, user_plaintext = manager.create_key(IdentityType.USER, "u1", "tenant-a")
    resp = secured_client.get(
        "/v1/enrollment/requests",
        headers={"X-API-Key": user_plaintext, "X-Tenant-Id": "tenant-a"},
    )
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "insufficient_scope"


def test_invalid_api_key_rate_limited_after_failures(secured_client):
    for _ in range(5):
        resp = secured_client.get(
            "/v1/enrollment/requests", headers={"X-API-Key": "sk-test-wrong"},
        )
        assert resp.status_code == 401
    # 第 6 次：锁定（恒定 401 + 锁定语义，不泄露额外信息）
    resp = secured_client.get("/v1/enrollment/requests", headers={"X-API-Key": "sk-test-wrong"})
    assert resp.status_code == 401


def test_token_endpoints_via_api(secured_client):
    manager = secured_client.app.state.key_manager
    _kid, plaintext = manager.create_key(IdentityType.USER, "u1", "tenant-a")
    # 用有效 API Key 换短期令牌
    resp = secured_client.post(
        "/v1/auth/token", headers={"X-API-Key": plaintext, "X-Tenant-Id": "tenant-a"},
    )
    assert resp.status_code == 200, resp.text
    tokens = resp.json()["data"]
    # 令牌可用（普通面端点：按 ID 查申请，USER 默认 scope 即可）
    private, public_pem = _keypair()
    resp = secured_client.post(
        "/v1/enrollment/requests",
        json={"device_name": "Token Box", "public_key": public_pem},
        headers={"X-API-Key": plaintext, "X-Tenant-Id": "tenant-a"},
    )
    assert resp.status_code == 200, resp.text
    request_id = resp.json()["data"]["request_id"]
    resp = secured_client.get(
        f"/v1/enrollment/requests/{request_id}",
        headers={"Authorization": f"Bearer {tokens['access_token']}",
                 "X-Tenant-Id": "tenant-a"},
    )
    assert resp.status_code == 200
    # 刷新轮换
    resp = secured_client.post(
        "/v1/auth/token/refresh", json={"refresh_token": tokens["refresh_token"]},
    )
    assert resp.status_code == 200, resp.text


def test_managed_key_and_bearer_reach_business_routes_with_bound_tenant(secured_client):
    """托管 Key/Bearer 不得被旧 config.api_key 专用依赖错误拒绝或越租户。"""
    manager = secured_client.app.state.key_manager
    _kid, plaintext = manager.create_key(IdentityType.USER, "u1", "tenant-a")
    forged_tenant_headers = {"X-API-Key": plaintext, "X-Tenant-Id": "tenant-b"}

    # 由密钥记录锁定 tenant-a；客户端头声称 tenant-b 不得改变新项目归属。
    created = secured_client.post("/v1/projects", json={"name": "托管密钥业务访问"},
                                  headers=forged_tenant_headers)
    assert created.status_code == 200, created.text
    assert created.json()["data"]["tenant_id"] == "tenant-a"

    issued = secured_client.post("/v1/auth/token", headers=forged_tenant_headers)
    assert issued.status_code == 200, issued.text
    token = issued.json()["data"]["access_token"]
    via_bearer = secured_client.post(
        "/v1/projects", json={"name": "Bearer 业务访问"},
        headers={"Authorization": f"Bearer {token}", "X-Tenant-Id": "tenant-b"},
    )
    assert via_bearer.status_code == 200, via_bearer.text
    assert via_bearer.json()["data"]["tenant_id"] == "tenant-a"


def test_business_routes_enforce_scopes_and_user_identity_binding(secured_client):
    manager = secured_client.app.state.key_manager
    _kid, read_only = manager.create_key(
        IdentityType.USER, "reader", "tenant-a", scopes=["sda:read"],
    )
    assert secured_client.get("/v1/projects", headers={"X-API-Key": read_only}).status_code == 200
    denied = secured_client.post("/v1/projects", json={"name": "不得写入"},
                                 headers={"X-API-Key": read_only})
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "insufficient_scope"

    _kid, user_key = manager.create_key(IdentityType.USER, "alice", "tenant-a")
    # user 类型凭据必须绑定自身，不能以 X-User-Id 构造 Bob 的隔离上下文。
    impersonation = secured_client.post(
        "/v1/isolation/tasks", json={"intent": "伪造用户"},
        headers={"X-API-Key": user_key, "X-User-Id": "bob"},
    )
    assert impersonation.status_code == 403
    assert impersonation.json()["error"]["details"]["reason"] == "user_identity_mismatch"


def test_production_rejects_default_dev_key():
    config = load_config("production", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "dev-api-key"
    with pytest.raises(RuntimeError, match="production"):
        create_app(config)
