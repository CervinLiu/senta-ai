"""自动分权与任务分级测试（1.0.17，SDA-GOV-006/007）。

点名覆盖：
- 简单任务走 L0/L1 最短路径
- 高风险任务强制 L5 和审批
- 复杂任务不能静默降级
- 未授权工具调用被拒绝（Broker：模型写了工具名也不自动放行）
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config
from senta.core.errors import ConflictError, PermissionDeniedError
from senta.governance.audit import AuditLog
from senta.isolation.classify import ClassificationSignals, TaskClassifier, TaskLevel
from senta.isolation.context import RequestContext
from senta.isolation.policy import (
    BROKER_GATED_CAPABILITIES,
    CapabilityBroker,
    ClassificationService,
    PolicyEngine,
)
from senta.storage.base import MemoryStorageAdapter


@pytest.fixture
def stack():
    storage = MemoryStorageAdapter()
    docs = storage.docs()
    audit = AuditLog(docs)
    return {
        "docs": docs, "audit": audit,
        "classifier": TaskClassifier(),
        "policy": PolicyEngine(),
        "service": ClassificationService(docs, audit),
        "broker": CapabilityBroker(docs, audit),
    }


@pytest.fixture
def ctx():
    return RequestContext(tenant_id="t1", user_id="alice", identity_id="user:alice")


# ---------- 点名：简单任务走 L0/L1 最短路径 ----------


def test_simple_task_takes_shortest_path(stack):
    # 空意图 → L0 本地处理
    r0 = stack["classifier"].classify(ClassificationSignals())
    assert r0.level == TaskLevel.L0_OFFLINE_LOCAL
    assert any("本地处理" in x for x in r0.reasons)
    # 简单状态查询 → L1：不建复杂 Agent 链、不调外部模型
    r1 = stack["classifier"].classify(ClassificationSignals(intent="查一下当前状态"))
    assert r1.level == TaskLevel.L1_TRIVIAL
    profile = stack["policy"].profile_for(r1)
    assert "model:standard" not in profile.allowed_capabilities
    assert profile.model_pool is False
    assert profile.requires_approval is False
    # 单模型标准问答 → L2（仍不是 L3/L4）
    r2 = stack["classifier"].classify(ClassificationSignals(
        intent="把这段摘要翻译成英文", uses_external_tool=True))
    assert r2.level == TaskLevel.L2_STANDARD


# ---------- 点名：高风险任务强制 L5 和审批 ----------


def test_high_risk_task_forces_l5_and_approval(stack):
    for signals in (
        ClassificationSignals(intent="给供应商付款", risk_level="high"),
        ClassificationSignals(intent="群发邮件", action_category="send_email"),
        ClassificationSignals(intent="删除生产数据", external_side_effects=True),
        ClassificationSignals(intent="读取他人项目", cross_user_or_tenant=True),
    ):
        result = stack["classifier"].classify(signals)
        assert result.level == TaskLevel.L5_HIGH_RISK, signals.intent
        profile = stack["policy"].profile_for(result)
        assert profile.requires_approval is True
        assert "approval:request" in profile.allowed_capabilities
        # 高风险能力不预置：必须经 Broker 显式授权
        assert "external:write" not in profile.allowed_capabilities
        assert "device:control" not in profile.allowed_capabilities
    # 模型判断"没问题"不是跳过确认门的理由：没有任何信号组合能让 L5 变 L2
    sneaky = ClassificationSignals(intent="给供应商付款", risk_level="high",
                                   declared_level="L1_trivial")
    assert stack["classifier"].classify(sneaky).level == TaskLevel.L5_HIGH_RISK


# ---------- 点名：复杂任务不能静默降级 ----------


def test_complex_task_cannot_be_silently_downgraded(stack):
    result = stack["classifier"].classify(ClassificationSignals(
        intent="比较三个供应商方案并给出推荐", requires_deliberation=True,
        modifies_persistent_data=True, evidence_sufficient=False))
    assert result.level == TaskLevel.L4_DELIBERATION
    profile = stack["policy"].profile_for(result)
    assert profile.model_pool is True and profile.max_parallel_models >= 2
    # 证据不足叠加持久化修改：至少 L3，且 deliberation 信号不被吞
    r2 = stack["classifier"].classify(ClassificationSignals(
        intent="整理证据", modifies_persistent_data=True, evidence_sufficient=False))
    assert r2.level == TaskLevel.L3_DECISION
    # 用户声明低等级不能把复杂任务压成简单任务
    r3 = stack["classifier"].classify(ClassificationSignals(
        intent="多方案比较", requires_deliberation=True, declared_level="L1_trivial"))
    assert r3.level == TaskLevel.L4_DELIBERATION


def test_declared_level_can_only_escalate(stack):
    base = ClassificationSignals(intent="查询状态")
    assert stack["classifier"].classify(base).level == TaskLevel.L1_TRIVIAL
    escalated = stack["classifier"].classify(
        base.model_copy(update={"declared_level": "L3_decision"}))
    assert escalated.level == TaskLevel.L3_DECISION
    # 非法声明被忽略且记录理由
    bogus = stack["classifier"].classify(
        base.model_copy(update={"declared_level": "L9_bogus"}))
    assert bogus.level == TaskLevel.L1_TRIVIAL
    assert any("忽略非法声明等级" in x for x in bogus.reasons)


# ---------- 点名：未授权工具调用被拒绝（Broker） ----------


def test_broker_requires_explicit_grant(stack, ctx):
    task_id = "TK-1"
    # 非 Broker 管控能力不得走 Broker（防绕过等级画像）
    with pytest.raises(PermissionDeniedError):
        stack["broker"].request(ctx, task_id, "tool:invoke")
    # 高风险能力：任务只能申请，申请不等于授予
    grant = stack["broker"].request(ctx, task_id, "external:write", reason="写外部系统")
    assert grant.granted_by == ""
    assert stack["broker"].has_grant(ctx, task_id, "external:write") is False
    # 授权后可用，撤销后立失效
    stack["broker"].grant(ctx, grant.grant_id, decided_by="alice")
    assert stack["broker"].has_grant(ctx, task_id, "external:write") is True
    stack["broker"].revoke(ctx, grant.grant_id, reason="计划变更")
    assert stack["broker"].has_grant(ctx, task_id, "external:write") is False
    # 已撤销不能重新授予
    with pytest.raises(ConflictError):
        stack["broker"].grant(ctx, grant.grant_id, decided_by="alice")


def test_broker_gate_covers_dangerous_capabilities(stack):
    assert set(BROKER_GATED_CAPABILITIES) == {"external:write", "device:control", "net:outbound"}


def test_broker_cross_user_denied(stack, ctx):
    other = RequestContext(tenant_id="t1", user_id="bob", identity_id="user:bob")
    grant = stack["broker"].request(ctx, "TK-1", "net:outbound")
    with pytest.raises(PermissionDeniedError):
        stack["broker"].grant(other, grant.grant_id)
    with pytest.raises(PermissionDeniedError):
        stack["broker"].revoke(other, grant.grant_id)


# ---------- 分类审计九字段 ----------


def test_classification_audit_nine_fields(stack, ctx):
    record, profile = stack["service"].classify_task(ctx, "TK-9", ClassificationSignals(
        intent="给供应商付款", risk_level="high"))
    events = [e for e in stack["audit"].list(limit=10**6)
              if e["event_type"] == "task.classified"]
    assert events
    payload = events[-1]["payload"]
    for key in ("classification", "classification_reasons", "selected_profile",
                "allowed_capabilities", "denied_capabilities", "model_pool",
                "requires_approval", "policy_version", "task_id"):
        assert key in payload, f"分级审计缺字段: {key}"
    assert payload["classification"] == "L5_high_risk"
    assert payload["requires_approval"] is True
    # 记录可回查
    assert stack["service"].get(ctx, "TK-9").classification_id == record.classification_id
    assert stack["service"].get(ctx, "TK-other") is None


def test_user_cannot_forge_capability_scope_via_body(stack):
    """等级/能力由服务端信号判定，请求体里的 declared_level 只升不降（API 层同）。"""
    result = stack["classifier"].classify(ClassificationSignals(
        intent="查询状态", declared_level="L5_high_risk"))
    # 声明可以升级（用户主动要求更严），但不能让高风险任务变简单
    assert result.level == TaskLevel.L5_HIGH_RISK
    profile = stack["policy"].profile_for(result)
    assert "external:write" not in profile.allowed_capabilities  # 仍不自动放行


# ---------- API 层 ----------


@pytest.fixture
def client():
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    config["isolation"] = {"workspace_root": "/tmp/sda-test-workspace",
                           "user_header": "X-User-Id"}
    return TestClient(create_app(config))


@pytest.fixture
def headers():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "t1", "X-User-Id": "alice"}


def test_api_classify_and_broker_flow(client, headers):
    task_id = client.post("/v1/isolation/tasks",
                          json={"intent": "整理预算证据", "project_id": "P-1"},
                          headers=headers).json()["data"]["task_id"]
    # 分级：高风险强制 L5
    resp = client.post(f"/v1/isolation/tasks/{task_id}/classify",
                       json={"intent": "给供应商付款", "risk_level": "high",
                             "declared_level": "L1_trivial"},
                       headers=headers)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["data"]["classification"]["level"] == "L5_high_risk"
    assert body["data"]["profile"]["requires_approval"] is True
    # 回查
    got = client.get(f"/v1/isolation/tasks/{task_id}/classification",
                     headers=headers).json()
    assert got["data"]["level"] == "L5_high_risk"
    assert got["data"]["policy_version"]
    # 能力申请 → 授权 → 撤销
    req = client.post("/v1/isolation/capabilities/requests",
                      json={"task_id": task_id, "capability": "external:write",
                            "reason": "写外部系统"},
                      headers=headers)
    assert req.status_code == 201
    grant_id = req.json()["data"]["grant_id"]
    granted = client.post(f"/v1/isolation/capabilities/grants/{grant_id}/grant",
                          json={"decided_by": "alice"}, headers=headers)
    assert granted.json()["data"]["granted_by"] == "alice"
    revoked = client.post(f"/v1/isolation/capabilities/grants/{grant_id}/revoke",
                          json={"reason": "计划变更"}, headers=headers)
    assert revoked.json()["data"]["revoked"] is True
    # 非管控能力走 Broker 被拒
    bad = client.post("/v1/isolation/capabilities/requests",
                      json={"task_id": task_id, "capability": "tool:invoke"},
                      headers=headers)
    assert bad.status_code == 403
    assert bad.json()["error"]["code"] == "permission_denied"


def test_api_classify_cross_user_denied(client, headers):
    task_id = client.post("/v1/isolation/tasks",
                          json={"intent": "x", "project_id": "P-1"},
                          headers=headers).json()["data"]["task_id"]
    resp = client.post(f"/v1/isolation/tasks/{task_id}/classify",
                       json={"intent": "x"},
                       headers={"X-API-Key": "test-key", "X-Tenant-Id": "t1",
                                "X-User-Id": "bob"})
    assert resp.status_code == 403


# ---------- F-83 意图关键词兜底（编排器漏传风险信号时的纵深防御） ----------


def test_intent_keyword_fallback_forces_l5(stack):
    """调用方漏传 action_category / risk_level 时，高风险意图文本仍强制 L5。"""
    for intent in ("删除数据库", "给供应商付款", "群发邮件给客户",
                   "帮我操盘这只股票", "批量注册账号"):
        result = stack["classifier"].classify(ClassificationSignals(intent=intent))
        assert result.level == TaskLevel.L5_HIGH_RISK, intent
        assert any("意图文本关键词" in r for r in result.reasons), intent
        profile = stack["policy"].profile_for(result)
        assert profile.requires_approval is True


def test_safe_intents_not_escalated_by_keywords(stack):
    """安全意图不得被关键词表误伤（误报 = 最短路径失效）。"""
    for intent in ("查询状态", "把摘要翻译成英文", "整理证据", "多方案比较",
                   "查一下当前状态"):
        result = stack["classifier"].classify(ClassificationSignals(intent=intent))
        assert result.level in (TaskLevel.L1_TRIVIAL, TaskLevel.L0_OFFLINE_LOCAL), intent


def test_explicit_category_takes_precedence_over_keywords(stack):
    """显式 action_category 优先于意图推导，理由标注来源。"""
    result = stack["classifier"].classify(ClassificationSignals(
        intent="删除数据库", action_category="delete_data"))
    assert result.level == TaskLevel.L5_HIGH_RISK
    assert any("显式信号" in r for r in result.reasons)
    # 不在高风险表内的显式类别不升 L5
    r2 = stack["classifier"].classify(ClassificationSignals(
        intent="查询状态", action_category="read_only"))
    assert r2.level == TaskLevel.L1_TRIVIAL
