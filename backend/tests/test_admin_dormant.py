"""管理面休眠预留测试（SDA-SEC-003，2.0.0）：12 端点 × 4 态势矩阵。

态势定义（D-124）：
- D1 休眠（默认）：开关关 → 403 `admin_dormant`（details.reason）+ admin.dormant_rejected 审计；
- D2 放权 + 正确 scope → 200/201 + 六字段信封 + admin.access_granted 审计；
- D3 放权 + 错误 scope → 403 `insufficient_scope`（details 含 required_scope）；
- D4 静态发现：12 端点路径/方法在 OpenAPI 与运行时注册表中齐备（防呆锚点）。

休眠断言**不依赖匿名降级行为**：dev/test 匿名主体持 ALL_SCOPES——
门控必须靠 admin_gate 开关而非 scope 缺失（休眠与 scope 解耦是 D-124 核心）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.auth.identities import IdentityType
from senta.core.config import load_config

# 12 端点（模板路径, 方法, 对应 admin scope, 放权态期望状态码）。
# 语义：POST /tenants 建资源 → 201；revoke 动作与其余读/改 → 200。
ADMIN_ENDPOINTS = [
    ("/v1/admin/tenants", "GET", "tenant:admin", 200),
    ("/v1/admin/tenants", "POST", "tenant:admin", 201),
    ("/v1/admin/tenants/{tenant_id}", "GET", "tenant:admin", 200),
    ("/v1/admin/tenants/{tenant_id}", "PATCH", "tenant:admin", 200),
    ("/v1/admin/users", "GET", "user:admin", 200),
    ("/v1/admin/users/{user_id}", "GET", "user:admin", 200),
    ("/v1/admin/users/{user_id}", "PATCH", "user:admin", 200),
    ("/v1/admin/audit/events", "GET", "audit:admin", 200),
    ("/v1/admin/capability-grants", "GET", "capability:admin", 200),
    ("/v1/admin/capability-grants/{grant_id}/revoke", "POST", "capability:admin", 200),
    ("/v1/admin/region-policies", "GET", "region:admin", 200),
    ("/v1/admin/region-policies/{tenant_id}", "PUT", "region:admin", 200),
]


def _fill(path: str) -> str:
    return (path.replace("{tenant_id}", "T-1")
                .replace("{user_id}", "U-1")
                .replace("{grant_id}", "G-1"))


def _config(*, admin_enabled: bool = False) -> dict:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    config["isolation"] = {"workspace_root": "/tmp/sda-test-workspace",
                           "user_header": "X-User-Id"}
    config["api"]["admin"] = {"enabled": admin_enabled}
    return config


@pytest.fixture
def dormant_client() -> TestClient:
    """休眠态（默认）：开关关。"""
    return TestClient(create_app(_config()))


@pytest.fixture
def enabled_client() -> TestClient:
    """放权态：开关开。"""
    return TestClient(create_app(_config(admin_enabled=True)))


def _scoped_key(client: TestClient, scopes: list[str]) -> str:
    _key_id, plaintext = client.app.state.key_manager.create_key(
        IdentityType.SERVICE, "admin-test", "t1", scopes=scopes)
    return plaintext


def _audit_types(client: TestClient) -> list[str]:
    return [e.get("event_type") for e in client.app.state.kernel.audit.list(limit=10**6)]


# ---------- D1 休眠态：12 端点全 403 admin_dormant ----------

@pytest.mark.parametrize("path,method,scope,expected", ADMIN_ENDPOINTS,
                         ids=[f"{m}:{p}" for p, m, _s, _e in ADMIN_ENDPOINTS])
def test_dormant_all_endpoints_403(dormant_client, path, method, scope, expected):
    resp = dormant_client.request(method, _fill(path), json={},
                                  headers={"X-API-Key": "test-key"})
    assert resp.status_code == 403, f"{method} {path} 休眠态应 403，实得 {resp.status_code}"
    body = resp.json()
    # 六字段失败信封（单轨，D-117）
    assert set(body) == {"ok", "data", "error", "trace_id", "request_id", "api_version"}
    assert body["ok"] is False and body["data"] is None
    assert body["error"]["code"] == "permission_denied"
    assert body["error"]["details"]["reason"] == "admin_dormant"
    # 休眠拦截审计留痕（拒绝路径与放行路径同权）
    assert "admin.dormant_rejected" in _audit_types(dormant_client)


def test_dormant_without_credentials_401_first(dormant_client):
    """未认证先过认证关（401），休眠闸在认证之后——不泄露管理面存在性以外的信息。"""
    resp = dormant_client.get("/v1/admin/tenants")
    assert resp.status_code == 401
    assert resp.json()["error"]["code"] == "unauthorized"


def test_dormant_independent_of_scope(dormant_client):
    """休眠与 scope 解耦（D-124）：持全部 scope 的密钥同样 403——
    dev/test 匿名主体持 ALL_SCOPES，门控必须靠开关而非 scope 缺失。"""
    from senta.auth.identities import ALL_SCOPES

    all_scopes = _scoped_key(dormant_client, list(ALL_SCOPES))
    resp = dormant_client.get("/v1/admin/tenants", headers={"X-API-Key": all_scopes})
    assert resp.status_code == 403
    assert resp.json()["error"]["details"]["reason"] == "admin_dormant"


# ---------- D2 放权态：正确 scope → 200/201 + 审计 ----------

@pytest.mark.parametrize("path,method,scope,expected", ADMIN_ENDPOINTS,
                         ids=[f"{m}:{p}" for p, m, _s, _e in ADMIN_ENDPOINTS])
def test_enabled_correct_scope_passes(enabled_client, path, method, scope, expected):
    key = _scoped_key(enabled_client, ["sda:read", "sda:write", scope])
    resp = enabled_client.request(method, _fill(path), json={},
                                  headers={"X-API-Key": key})
    assert resp.status_code == expected, \
        f"{method} {path} 放权态应 {expected}，实得 {resp.status_code}: {resp.text}"
    body = resp.json()
    assert set(body) == {"ok", "data", "error", "trace_id", "request_id", "api_version"}
    assert body["ok"] is True and body["error"] is None
    assert body["data"]["reserved"] is True
    # 放行审计（TB-01：放权态只断言状态码 + 信封外壳 + 审计存在）
    assert "admin.access_granted" in _audit_types(enabled_client)


# ---------- D3 放权态：错误 scope → 403 insufficient_scope ----------

@pytest.mark.parametrize("path,method,scope,expected", ADMIN_ENDPOINTS,
                         ids=[f"{m}:{p}" for p, m, _s, _e in ADMIN_ENDPOINTS])
def test_enabled_wrong_scope_403(enabled_client, path, method, scope, expected):
    key = _scoped_key(enabled_client, ["sda:read", "sda:write"])  # 无任何 admin scope
    resp = enabled_client.request(method, _fill(path), json={},
                                  headers={"X-API-Key": key})
    assert resp.status_code == 403
    body = resp.json()
    assert body["error"]["code"] == "insufficient_scope"
    assert body["error"]["details"]["required_scope"] == scope
    # scope 拒绝不留 access_granted（放行审计完整性）
    assert "admin.access_granted" not in _audit_types(enabled_client)


# ---------- D4 静态发现：OpenAPI 与运行时注册表 12 端点齐备 ----------

def test_openapi_and_runtime_route_parity(dormant_client):
    spec = dormant_client.get("/openapi.json").json()
    spec_pairs = {
        (path, method)
        for path, item in spec["paths"].items()
        for method in item
        if method in ("get", "post", "put", "patch", "delete")
    }
    # FastAPI 0.162 将 include_router 结果保留为 _IncludedRouter，不能再只
    # 遍历 app.routes 中的平铺 APIRoute；还原原始 router 的实际 prefix。
    runtime_pairs = set()
    for included in dormant_client.app.routes:
        original = getattr(included, "original_router", None)
        context = getattr(included, "include_context", None)
        if original is None or context is None:
            continue
        prefix = context.prefix.rstrip("/")
        for route in original.routes:
            for method in (getattr(route, "methods", None) or []):
                if method != "HEAD":
                    runtime_pairs.add((f"{prefix}{route.path}", method.lower()))
    for path, method, _scope, _expected in ADMIN_ENDPOINTS:
        assert (path, method.lower()) in spec_pairs, f"OpenAPI 缺管理面端点 {method} {path}"
        assert (path, method.lower()) in runtime_pairs, f"运行时缺管理面端点 {method} {path}"


def test_admin_scope_count_and_naming():
    """5 个 admin scope 常量齐备且进 ALL_SCOPES（放权后门禁的底座）。"""
    from senta.auth.identities import ALL_SCOPES

    for scope in ("tenant:admin", "user:admin", "audit:admin",
                  "capability:admin", "region:admin"):
        assert scope in ALL_SCOPES, f"{scope} 未进 ALL_SCOPES"
