"""区域模型路由测试（1.0.17，SDA-GOV-008）。

点名覆盖：
- IP unknown 使用安全默认
- 禁止跨区域模型被拒绝
- 允许跨区域 Fallback 有审计
- 不记录完整 IP 和密钥
- 中英混合和日语路由由批次 D 语音测试覆盖（语言信号不进区域判断）
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config
from senta.core.errors import PermissionDeniedError
from senta.governance.audit import AuditLog
from senta.isolation.context import RequestContext
from senta.isolation.region import (
    Region,
    RegionAuditLog,
    RegionResolver,
    RegionalModelRouter,
    NetworkPolicy,
)
from senta.storage.base import MemoryStorageAdapter


@pytest.fixture
def ctx():
    return RequestContext(tenant_id="t1", user_id="alice", identity_id="user:alice")


@pytest.fixture
def stack():
    storage = MemoryStorageAdapter()
    docs = storage.docs()
    audit = AuditLog(docs)
    return {"docs": docs, "audit": audit}


# ---------- 点名：IP unknown 使用安全默认 ----------


def test_unknown_region_uses_safe_default(stack):
    resolver = RegionResolver()  # 无地理库：不猜
    res = resolver.resolve(ip="1.2.3.4")
    assert res.region == Region.UNKNOWN
    assert res.basis == "policy_default"
    assert res.ip_hash == ""          # 没有地理库时连哈希都不产生
    # unknown → 安全默认序：国内优先
    policy = NetworkPolicy(allowed_model_regions=("mainland_cn", "oversea"))
    router = RegionalModelRouter({"m-cn": "mainland_cn", "m-os": "oversea"}, policy)
    ordered, reasons = router.order_adapters(res, ["m-os", "m-cn"])
    assert ordered[0] == "m-cn"
    assert any("安全默认" in r for r in reasons)


def test_unknown_region_does_not_guess_from_garbage(stack):
    resolver = RegionResolver(geo_lookup=lambda ip: "mars")
    res = resolver.resolve(ip="1.2.3.4")
    assert res.region == Region.UNKNOWN
    assert any("无法识别" in r for r in res.reasons)


# ---------- 点名：禁止跨区域模型被拒绝 ----------


def test_denied_region_model_rejected(stack):
    policy = NetworkPolicy(deny_model_regions=("oversea",),
                           allowed_model_regions=("mainland_cn",))
    router = RegionalModelRouter({"m-cn": "mainland_cn", "m-os": "oversea"}, policy)
    res = RegionResolver().resolve(tenant_region="mainland_cn")
    verdict = router.check_adapter("m-os", res)
    assert verdict.allowed is False
    assert "deny" in verdict.reason
    # 排序时直接剔除，不垫底
    ordered, reasons = router.order_adapters(res, ["m-cn", "m-os"])
    assert ordered == ["m-cn"]
    assert any("剔除 m-os" in r for r in reasons)


def test_allowed_list_gate(stack):
    policy = NetworkPolicy(allowed_model_regions=("mainland_cn",))
    router = RegionalModelRouter({"m-cn": "mainland_cn", "m-hk": "hong_kong_macau_tw"}, policy)
    res = RegionResolver().resolve(tenant_region="mainland_cn")
    assert router.check_adapter("m-cn", res).allowed is True
    assert router.check_adapter("m-hk", res).allowed is False


# ---------- 点名：允许跨区域 Fallback 有审计 ----------


def test_cross_region_fallback_audited(stack, ctx):
    policy = NetworkPolicy(cross_region_fallback=True)
    router = RegionalModelRouter({"m-cn": "mainland_cn", "m-os": "oversea"}, policy)
    res = RegionResolver().resolve(tenant_region="mainland_cn")
    verdict = router.check_adapter("m-os", res)
    assert verdict.allowed is True and verdict.fallback_used is True
    # 排序：本区候选在前，区域外垫底
    ordered, reasons = router.order_adapters(res, ["m-os", "m-cn"])
    assert ordered == ["m-cn", "m-os"]
    assert any("Fallback" in r for r in reasons)
    # 审计落库：含脱敏判断、策略版本、选中区域、Fallback 原因
    audit_log = RegionAuditLog(stack["docs"], stack["audit"])
    audit_log.record(ctx, res, "oversea", "m-os", fallback_reason="跨区域 Fallback 启用",
                     policy=policy)
    events = [e for e in stack["audit"].list(limit=10**6)
              if e["event_type"] == "region.route_decided"]
    assert events
    payload = events[-1]["payload"]
    assert payload["selected_region"] == "oversea"
    assert payload["fallback_reason"] == "跨区域 Fallback 启用"
    assert payload["policy_version"] == policy.policy_version
    assert payload["region_resolution"]["region"] == "mainland_cn"


def test_sensitive_data_blocks_cross_region(stack):
    policy = NetworkPolicy(cross_region_fallback=True,
                           sensitive_data_cross_region_policy="deny")
    router = RegionalModelRouter({"m-cn": "mainland_cn", "m-os": "oversea"}, policy)
    res = RegionResolver().resolve(tenant_region="mainland_cn")
    # 非敏感：允许垫底
    ordered, _ = router.order_adapters(res, ["m-os", "m-cn"], sensitive=False)
    assert ordered == ["m-cn", "m-os"]
    # 敏感：剔除区域外候选
    ordered_s, reasons = router.order_adapters(res, ["m-os", "m-cn"], sensitive=True)
    assert ordered_s == ["m-cn"]
    assert any("剔除" in r for r in reasons)
    assert router.check_adapter("m-os", res, sensitive=True).allowed is False


# ---------- 点名：不记录完整 IP 和密钥 ----------


def test_audit_never_contains_raw_ip_or_keys(stack, ctx):
    policy = NetworkPolicy(cross_region_fallback=True)
    router = RegionalModelRouter({"m-cn": "mainland_cn", "m-os": "oversea"}, policy)
    resolver = RegionResolver(geo_lookup=lambda ip: "oversea")
    res = resolver.resolve(ip="203.0.113.77")
    assert res.ip_hash and res.ip_hash != "203.0.113.77"
    audit_log = RegionAuditLog(stack["docs"], stack["audit"])
    audit_log.record(ctx, res, "oversea", "m-os", policy=policy)
    events = [e for e in stack["audit"].list(limit=10**6)
              if e["event_type"] == "region.route_decided"]
    blob = str(events[-1])
    assert "203.0.113.77" not in blob          # 完整 IP 不入审计
    assert res.ip_hash in blob                 # 脱敏哈希在
    # 载荷自检：敏感字段名一律拒绝（含 ip/api_key/token 等）
    with pytest.raises(PermissionDeniedError):
        RegionAuditLog._assert_no_secrets({"ip": "1.2.3.4"})
    with pytest.raises(PermissionDeniedError):
        RegionAuditLog._assert_no_secrets({"api_key": "sk-xxx"})


def test_resolver_user_choice_gated_by_compliance():
    resolver = RegionResolver()
    res = resolver.resolve(user_choice="oversea", compliance_allows_user_choice=False,
                           tenant_region="mainland_cn")
    assert res.region == Region.MAINLAND_CN
    assert any("合规策略拒绝" in r for r in res.reasons)
    res2 = resolver.resolve(user_choice="oversea", compliance_allows_user_choice=True)
    assert res2.region == Region.OVERSEA and res2.basis == "user_choice"


def test_ip_is_reference_not_identity():
    """IP 只作路由参考：即便地理库给了区域，用户显式选择仍覆盖。"""
    resolver = RegionResolver(geo_lookup=lambda ip: "oversea")
    res = resolver.resolve(ip="1.2.3.4", user_choice="mainland_cn")
    assert res.region == Region.MAINLAND_CN
    assert res.basis == "user_choice"


# ---------- API 层 ----------


@pytest.fixture
def client():
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    config["isolation"] = {
        "workspace_root": "/tmp/sda-test-workspace",
        "user_header": "X-User-Id",
        "region_policy": {"allowed_model_regions": ["mainland_cn"],
                          "deny_model_regions": ["oversea"],
                          "cross_region_fallback": False},
    }
    config["models"]["regions"] = {"m-cn": "mainland_cn", "m-os": "oversea"}
    return TestClient(create_app(config))


@pytest.fixture
def headers():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "t1", "X-User-Id": "alice"}


def test_api_region_flow(client, headers):
    # unknown → 安全默认
    res = client.post("/v1/isolation/region/resolve", json={"ip": "1.2.3.4"},
                      headers=headers).json()
    assert res["ok"] is True
    assert res["data"]["region"] == "unknown"
    assert res["data"]["ip_hash"] == ""      # 不回显任何 IP 信息
    # 路由：deny 区被剔除
    routed = client.post("/v1/isolation/region/route",
                         json={"tenant_region": "mainland_cn",
                               "adapters": ["m-cn", "m-os"]},
                         headers=headers).json()
    assert routed["data"]["ordered_adapters"] == ["m-cn"]
    assert routed["data"]["selected"] == "m-cn"
    assert any("剔除 m-os" in r for r in routed["data"]["reasons"])
    # 策略可视
    pol = client.get("/v1/isolation/region/policy", headers=headers).json()
    assert pol["data"]["deny_model_regions"] == ["oversea"]


def test_api_region_resolve_does_not_echo_ip(client, headers):
    resp = client.post("/v1/isolation/region/resolve",
                       json={"ip": "198.51.100.9", "tenant_region": "mainland_cn"},
                       headers=headers)
    assert "198.51.100.9" not in resp.text
