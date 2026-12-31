"""验收补缺测试（1.0.13）：Agent 撤销/复盘、连接器调用审计、租户隔离、决策列表。

对应验收条件：
- 项 12：Agent 执行计划、审批、工具调用、回执、撤销/补偿和复盘；
- 项 13：连接器注册、权限、超时、重试、幂等和审计；
- 项 8：删除、导出、备份、恢复和租户隔离；
- 项 7：完整公共 API（项目决策列表补齐）。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config
from senta.core.errors import ConflictError, NotFoundError
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


def make_kernel() -> SdaKernel:
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"},
                "decision": {"hard_constraint_action": "eliminate"},
                "api": {}, "logging": {}, "governance": {}},
        storage=MemoryStorageAdapter(),
    )


def make_evaluated(kernel: SdaKernel):
    """一个已评估的决策 + 计划（供撤销/复盘测试）。"""
    project = kernel.create_project("补缺项目")
    decision = kernel.create_decision(project.project_id, "选方案")
    from senta.domain.context import Option, Preference

    kernel.update_decision_context(
        decision.decision_id,
        {
            "options": [
                Option(option_id="O1", name="A",
                       attributes={"budget": 4000, "value": 60, "risk": 20,
                                   "feasibility": 90, "weeks": 2}),
                Option(option_id="O2", name="B",
                       attributes={"budget": 9000, "value": 90, "risk": 40,
                                   "feasibility": 80, "weeks": 3}),
            ],
            "preferences": [
                Preference(preference_id="P1", dimension="value", weight=0.5, direction="max"),
                Preference(preference_id="P2", dimension="cost", weight=0.5, direction="min"),
            ],
        },
    )
    result = kernel.evaluate_decision(decision.decision_id)
    plan = kernel.create_plan(
        decision.decision_id, "测试计划",
        tasks=[
            {"title": "任务一", "owner_kind": "human", "risk_level": "low"},
            {"title": "任务二", "owner_kind": "human", "risk_level": "medium"},
        ],
    )
    return project, decision, result, plan


# ================= 撤销（项 12） =================


def test_revoke_pending_task(kernel):
    _, _, _, plan = make_evaluated(kernel)
    kernel.revoke_task(plan.plan_id, "T01", reason="需求变更", revoked_by="alice")
    task = next(t for t in kernel.get_plan(plan.plan_id).tasks if t.task_id == "T01")
    assert str(task.status) == "revoked"
    assert task.revoke_reason == "需求变更"
    assert task.revoked_by == "alice"
    events = [e for e in kernel.audit.list() if e["event_type"] == "task.revoked"]
    assert len(events) == 1
    assert events[0]["payload"]["reason"] == "需求变更"


def test_revoke_terminal_task_conflict(kernel):
    _, _, _, plan = make_evaluated(kernel)
    from senta.agent import MockExecutor

    kernel.execute_task(plan.plan_id, "T01", MockExecutor())
    with pytest.raises(ConflictError, match="不可撤销"):
        kernel.revoke_task(plan.plan_id, "T01")


def test_revoke_missing_task(kernel):
    _, _, _, plan = make_evaluated(kernel)
    with pytest.raises(NotFoundError, match="任务不存在"):
        kernel.revoke_task(plan.plan_id, "T99")


# ================= 复盘（项 12） =================


def test_retrospect_snapshots_expected_and_writes_back(kernel):
    _, decision, result, plan = make_evaluated(kernel)
    retrospect = kernel.create_retrospect(
        decision.decision_id,
        plan_id=plan.plan_id,
        actual_outcome="partial",
        actual_result="实际参与人数低于预期 20%",
        observations=["场地容量是瓶颈"],
        metrics={"participants": 80},
        lessons=["下次把场地容量列为硬约束"],
        rating=3,
        created_by="bob",
    )
    # 预期快照自 DecisionResult（推荐项/原因/风险）
    assert retrospect.expected["option_id"] == result.recommended_option_id
    assert retrospect.expected["reasons"] == result.reasons
    # 回写决策上下文（只追加关联）
    assert decision.decision_id and retrospect.retrospect_id in \
        kernel.get_decision(decision.decision_id).retrospect_ids
    # 可检索
    assert len(kernel.list_retrospects(decision.decision_id)) == 1
    events = [e for e in kernel.audit.list() if e["event_type"] == "retrospect.created"]
    assert events[0]["payload"]["outcome"] == "partial"


def test_retrospect_missing_decision(kernel):
    with pytest.raises(NotFoundError):
        kernel.create_retrospect("D-missing")


# ================= 连接器审计（项 13） =================


def test_connector_invoke_audited(client, auth):
    resp = client.post("/v1/connectors/mock-notifier/invoke",
                       json={"payload": {"channel": "console", "message": "hi"},
                             "scopes": ["notify:internal"]},
                       headers=auth)
    assert resp.status_code == 200
    events = [e for e in client.app.state.kernel.audit.list()
              if e["event_type"] == "connector.invoked"]
    assert len(events) == 1
    assert events[0]["payload"]["status"] == "succeeded"


def test_connector_compensate_audited(client, auth):
    client.post("/v1/connectors/mock-notifier/invoke",
                json={"payload": {"message": "hi"}, "scopes": ["notify:internal"]},
                headers=auth)
    resp = client.post("/v1/connectors/mock-notifier/compensate",
                       json={"receipt": {}}, headers=auth)
    assert resp.status_code == 200
    events = [e for e in client.app.state.kernel.audit.list()
              if e["event_type"] == "connector.compensated"]
    assert len(events) == 1


# ================= 租户隔离（项 8） =================


def test_tenant_isolation(client):
    auth = {"X-API-Key": "test-key"}
    tenant_a = {"X-API-Key": "test-key", "X-Tenant-Id": "tenant-a"}
    tenant_b = {"X-API-Key": "test-key", "X-Tenant-Id": "tenant-b"}
    # 租户 A 建项目
    resp = client.post("/v1/projects", json={"name": "A 的项目"}, headers=tenant_a)
    assert resp.status_code == 200
    project_a = resp.json()["data"]["project_id"]
    assert resp.json()["data"]["tenant_id"] == "tenant-a"
    # 租户 B 列表看不到 A 的项目
    resp = client.get("/v1/projects", headers=tenant_b)
    assert project_a not in [p["project_id"] for p in resp.json()["data"]]
    # 租户 B 直接访问 A 的项目 → 403
    resp = client.get(f"/v1/projects/{project_a}", headers=tenant_b)
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "permission_denied"
    # 租户 B 删除 A 的项目 → 403（数据不被跨租户抹掉）
    resp = client.delete(f"/v1/projects/{project_a}", headers=tenant_b)
    assert resp.status_code == 403
    # 租户 A 自己可访问
    assert client.get(f"/v1/projects/{project_a}", headers=tenant_a).status_code == 200
    # 无租户头 = default 租户（向后兼容）
    resp = client.post("/v1/projects", json={"name": "默认租户"}, headers=auth)
    assert resp.json()["data"]["tenant_id"] == "default"


# ================= 公共 API 完整性（项 7） =================


def test_list_project_decisions(client, auth, project_id):
    resp = client.post(f"/v1/projects/{project_id}/decisions",
                       json={"problem": "测试决策"}, headers=auth)
    decision_id = resp.json()["data"]["decision_id"]
    resp = client.get(f"/v1/projects/{project_id}/decisions", headers=auth)
    assert resp.status_code == 200
    assert decision_id in [d["decision_id"] for d in resp.json()["data"]]


def test_revoke_and_retrospect_api_flow(client, auth):
    # 建项目 → 决策 → 上下文 → 评估 → 计划 → 撤销 → 复盘
    resp = client.post("/v1/projects", json={"name": "API 补缺流"}, headers=auth)
    project_id = resp.json()["data"]["project_id"]
    resp = client.post(f"/v1/projects/{project_id}/decisions",
                       json={"problem": "预算 1 万选方案"}, headers=auth)
    decision_id = resp.json()["data"]["decision_id"]
    client.patch(f"/v1/decisions/{decision_id}/context", json={
        "options": [
            {"option_id": "O1", "name": "A",
             "attributes": {"budget": 4000, "value": 60, "risk": 20,
                            "feasibility": 90, "weeks": 2}},
            {"option_id": "O2", "name": "B",
             "attributes": {"budget": 9000, "value": 90, "risk": 40,
                            "feasibility": 80, "weeks": 3}},
        ],
        "preferences": [
            {"preference_id": "P1", "dimension": "value", "weight": 0.5, "direction": "max"},
            {"preference_id": "P2", "dimension": "cost", "weight": 0.5, "direction": "min"},
        ],
    }, headers=auth)
    client.post(f"/v1/decisions/{decision_id}/evaluate", headers=auth)
    resp = client.post(f"/v1/decisions/{decision_id}/plan", headers=auth)
    plan_id = resp.json()["data"]["plan_id"]

    # 撤销一个未执行任务
    resp = client.post(f"/v1/plans/{plan_id}/tasks/T02/revoke",
                       json={"reason": "范围收窄"}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "revoked"
    # 终态任务再撤 → 409（先执行 T01 再撤）
    client.post(f"/v1/tasks/{plan_id}/T01/execute", json={}, headers=auth)
    resp = client.post(f"/v1/plans/{plan_id}/tasks/T01/revoke", headers=auth)
    assert resp.status_code == 409

    # 复盘（review 升级为结构化 retrospect）
    resp = client.post(f"/v1/decisions/{decision_id}/review", json={
        "outcome": "succeeded",
        "actual_result": "按计划完成，参与人数达标",
        "lessons": ["预算约束设置合理"],
        "rating": 4,
    }, headers=auth)
    assert resp.status_code == 200
    retrospect_id = resp.json()["data"]["retrospect_id"]
    resp = client.get(f"/v1/decisions/{decision_id}/retrospects", headers=auth)
    assert retrospect_id in [r["retrospect_id"] for r in resp.json()["data"]]
    # 复盘也可经 execution 路由提交
    resp = client.post(f"/v1/decisions/{decision_id}/retrospect", json={
        "actual_outcome": "partial", "lessons": ["备用场地要提前订"],
    }, headers=auth)
    assert resp.status_code == 200


@pytest.fixture
def kernel() -> SdaKernel:
    return make_kernel()


@pytest.fixture
def client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


@pytest.fixture
def auth(client):
    return {"X-API-Key": "test-key"}


@pytest.fixture
def project_id(client, auth) -> str:
    resp = client.post("/v1/projects", json={"name": "补缺 API 项目"}, headers=auth)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["project_id"]
