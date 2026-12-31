"""公共 API 测试：每个路由族至少一个正常与一个错误用例。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config


@pytest.fixture
def client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    app = create_app(config)
    return TestClient(app)


@pytest.fixture
def auth(client):
    return {"X-API-Key": "test-key"}


@pytest.fixture
def project_id(client, auth) -> str:
    resp = client.post("/v1/projects", json={"name": "API 测试项目"}, headers=auth)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["project_id"]


def test_list_projects(client, auth, project_id):
    resp = client.get("/v1/projects", headers=auth)
    assert resp.status_code == 200
    ids = [p["project_id"] for p in resp.json()["data"]]
    assert project_id in ids
    # 未认证不得访问
    assert client.get("/v1/projects").status_code == 401


# ---------- 健康与系统 ----------

def test_health(client):
    resp = client.get("/v1/health")
    assert resp.status_code == 200
    # 2.0.0（D-117/D-122）：health 迁入六字段信封，载荷在 data 子对象
    assert resp.json()["data"]["status"] == "ok"


def test_metrics(client, auth):
    resp = client.get("/v1/metrics", headers=auth)
    assert resp.status_code == 200
    assert "model_calls" in resp.json()["data"]


def test_schema_endpoint(client, auth):
    resp = client.get("/v1/schemas/decision_context", headers=auth)
    assert resp.status_code == 200
    assert resp.json()["data"]["title"] == "DecisionContext"


def test_unknown_schema_404(client, auth):
    resp = client.get("/v1/schemas/nope", headers=auth)
    assert resp.status_code == 404
    assert resp.json()["error"]["code"] == "not_found"


def test_auth_required(client):
    resp = client.post("/v1/projects", json={"name": "x"})
    assert resp.status_code == 401


# ---------- 项目 ----------

def test_project_crud(client, auth, project_id):
    resp = client.get(f"/v1/projects/{project_id}", headers=auth)
    assert resp.status_code == 200
    resp = client.patch(f"/v1/projects/{project_id}", json={"description": "改"}, headers=auth)
    assert resp.json()["data"]["description"] == "改"
    resp = client.delete(f"/v1/projects/{project_id}", headers=auth)
    assert resp.status_code == 200
    resp = client.get(f"/v1/projects/{project_id}", headers=auth)
    assert resp.status_code == 404  # 已删除项目不可读


# ---------- 会话与决策 ----------

def test_conversation_message_and_decision_flow(client, auth, project_id):
    resp = client.post(f"/v1/projects/{project_id}/conversations",
                       json={"title": "t"}, headers=auth)
    conversation_id = resp.json()["data"]["conversation_id"]

    resp = client.post(f"/v1/conversations/{conversation_id}/messages",
                       json={"content": "预算一万元以内，想办讲座，候选有方案A和方案B"}, headers=auth)
    assert resp.status_code == 200
    reply = resp.json()["data"]
    assert reply["rational"]

    resp = client.post(f"/v1/projects/{project_id}/decisions",
                       json={"problem": "办讲座还是市集"}, headers=auth)
    decision_id = resp.json()["data"]["decision_id"]

    # 注入选项与偏好
    client.patch(f"/v1/decisions/{decision_id}/context", json={
        "options": [
            {"option_id": "O1", "name": "讲座",
             "attributes": {"budget": 4000, "value": 60, "risk": 20,
                            "feasibility": 90, "weeks": 2}},
            {"option_id": "O2", "name": "市集",
             "attributes": {"budget": 9000, "value": 90, "risk": 40,
                            "feasibility": 80, "weeks": 3}},
        ],
        "preferences": [
            {"preference_id": "P1", "dimension": "value", "weight": 0.4, "direction": "max"},
            {"preference_id": "P2", "dimension": "cost", "weight": 0.3, "direction": "min"},
            {"preference_id": "P3", "dimension": "risk", "weight": 0.3, "direction": "min"},
        ],
        "constraints": [
            {"constraint_id": "C1", "kind": "hard", "statement": "预算<=10000",
             "check": {"attribute": "budget", "op": "<=", "value": 10000}},
        ],
    }, headers=auth)

    # 确认理解 → 评估
    client.post(f"/v1/decisions/{decision_id}/understand", json={"approved": True}, headers=auth)
    resp = client.post(f"/v1/decisions/{decision_id}/evaluate", headers=auth)
    assert resp.status_code == 200
    result = resp.json()["data"]
    assert result["recommended_option_id"] in ("O1", "O2")
    assert result["reproducible_hash"]

    # 模拟
    resp = client.post(f"/v1/decisions/{decision_id}/simulate",
                       json={"name": "预算减半", "changes": {"preferences": {"cost": 0.9}}},
                       headers=auth)
    assert resp.status_code == 200
    assert "explanation" in resp.json()["data"]

    # 多次自决与综合
    resp = client.post(f"/v1/decisions/{decision_id}/self-decide", headers=auth)
    assert resp.status_code == 200
    assert len(resp.json()["data"]["branches"]) == 6
    resp = client.post(f"/v1/decisions/{decision_id}/synthesize", headers=auth)
    assert resp.json()["data"]["synthesized_recommendation"]

    # 计划与执行
    resp = client.post(f"/v1/decisions/{decision_id}/plan", headers=auth)
    assert resp.status_code == 200
    plan_id = resp.json()["data"]["plan_id"]
    resp = client.post(f"/v1/tasks/{plan_id}/T01/execute",
                       json={"executor": "mock", "approved": True}, headers=auth)
    assert resp.json()["data"]["status"] == "succeeded"

    # 审批流：高风险任务需审批
    resp = client.post(f"/v1/plans/{plan_id}/tasks", json={"tasks": [
        {"title": "高风险动作", "risk_level": "high", "approval_required": True},
    ]}, headers=auth)
    resp = client.post(f"/v1/tasks/{plan_id}/T01/execute", json={"executor": "mock"}, headers=auth)
    assert resp.status_code == 403  # 未经审批被阻断
    assert resp.json()["error"]["code"] in ("permission_denied", "high_risk_blocked")

    # 导入导出
    resp = client.get(f"/v1/decisions/{decision_id}/export?format=markdown", headers=auth)
    assert resp.status_code == 200 and "决策档案" in resp.text
    resp = client.get(f"/v1/decisions/{decision_id}/export?format=brief", headers=auth)
    assert "推荐" in resp.text

    # 复盘（SDA-AGT-003：结构化 retrospect 落库 + 回写决策上下文）
    resp = client.post(f"/v1/decisions/{decision_id}/review",
                       json={"outcome": "succeeded", "lessons": ["提前确认保险"]}, headers=auth)
    assert resp.json()["data"]["retrospect_id"]
    resp = client.get(f"/v1/decisions/{decision_id}/retrospects", headers=auth)
    assert len(resp.json()["data"]) == 1


def test_understood_candidate_cannot_be_evaluated(client, auth, project_id):
    """聊天提取的候选必须经用户确认；understood 不是可评分状态。"""
    conversation = client.post(
        f"/v1/projects/{project_id}/conversations", json={"title": "确认门"}, headers=auth
    ).json()["data"]["conversation_id"]
    decision = client.post(
        f"/v1/projects/{project_id}/decisions",
        json={"problem": "是否办活动", "conversation_id": conversation}, headers=auth,
    ).json()["data"]["decision_id"]
    message = client.post(
        f"/v1/conversations/{conversation}/messages",
        json={"content": "预算不超过一万元，候选有方案A和方案B"}, headers=auth,
    )
    assert message.status_code == 200
    context = client.get(f"/v1/decisions/{decision}", headers=auth).json()["data"]["context"]
    assert context["status"] == "understood"

    blocked = client.post(f"/v1/decisions/{decision}/evaluate", headers=auth)
    assert blocked.status_code == 400
    assert "不允许评估" in blocked.json()["error"]["message"]


def test_evidence_upload_and_extract(client, auth, project_id):
    resp = client.post(
        f"/v1/projects/{project_id}/evidence",
        files={"file": ("报价.txt", "场地每场800元".encode("utf-8"), "text/plain")},
        headers=auth,
    )
    assert resp.status_code == 200, resp.text
    evidence_id = resp.json()["data"]["evidence_id"]
    resp = client.get(f"/v1/evidence/{evidence_id}", headers=auth)
    assert resp.json()["data"]["title"] == "报价.txt"
    resp = client.patch(f"/v1/evidence/{evidence_id}",
                        json={"classification": "budget"}, headers=auth)
    assert resp.json()["data"]["classification"] == "budget"
    resp = client.delete(f"/v1/evidence/{evidence_id}", headers=auth)
    assert resp.status_code == 200
    resp = client.get(f"/v1/evidence/{evidence_id}", headers=auth)
    assert resp.status_code == 410  # Withdrawn evidence is explicitly Gone, not an unknown ID.


def test_connectors_list_and_invoke(client, auth):
    resp = client.get("/v1/connectors", headers=auth)
    assert resp.status_code == 200
    ids = {c["connector_id"] for c in resp.json()["data"]["connectors"]}
    assert "mock-hardware-bridge" in ids
    # 无密钥泄露
    assert all(c["has_credentials"] is False for c in resp.json()["data"]["connectors"])

    resp = client.post("/v1/connectors/mock-notifier/invoke",
                       json={"payload": {"message": "hi"},
                             "scopes": ["notify:internal"], "approved": True},
                       headers=auth)
    assert resp.json()["data"]["status"] == "succeeded"

    # 错误用例：缺权限范围
    resp = client.post("/v1/connectors/mock-notifier/invoke",
                       json={"payload": {}, "scopes": ["email:send"], "approved": True},
                       headers=auth)
    assert resp.status_code == 403


def test_automation_lifecycle(client, auth, project_id):
    resp = client.post("/v1/automations", json={
        "project_id": project_id, "name": "定时通知",
        "trigger": {"kind": "schedule", "spec": {"interval_seconds": 60}},
        "action": {"kind": "notify"},
    }, headers=auth)
    assert resp.status_code == 200
    automation_id = resp.json()["data"]["automation_id"]
    resp = client.get(f"/v1/automations?project_id={project_id}", headers=auth)
    assert len(resp.json()["data"]) == 1
    resp = client.post("/v1/automations/tick", headers=auth)
    assert resp.status_code == 200
    resp = client.patch(f"/v1/automations/{automation_id}", json={"action": "pause"}, headers=auth)
    assert resp.json()["data"]["status"] == "paused"
    resp = client.get(f"/v1/automations/{automation_id}/runs", headers=auth)
    assert resp.status_code == 200


def test_data_export_backup_restore(client, auth, project_id):
    resp = client.get(f"/v1/projects/{project_id}/export", headers=auth)
    assert resp.status_code == 200
    resp = client.post(f"/v1/projects/{project_id}/backups", json={"label": "v1"}, headers=auth)
    backup_id = resp.json()["data"]["backup_id"]
    resp = client.get(f"/v1/projects/{project_id}/backups", headers=auth)
    assert any(b["backup_id"] == backup_id for b in resp.json()["data"])
    resp = client.post(f"/v1/backups/{backup_id}/restore", headers=auth)
    assert resp.status_code == 200


def test_context_file_import_roundtrip(client, auth, project_id):
    resp = client.post(f"/v1/projects/{project_id}/decisions",
                       json={"problem": "导入测试"}, headers=auth)
    decision_id = resp.json()["data"]["decision_id"]
    client.patch(f"/v1/decisions/{decision_id}/context", json={
        "options": [{"option_id": "X1", "name": "导入方案", "attributes": {"budget": 100}}],
    }, headers=auth)
    exported = client.get(f"/v1/decisions/{decision_id}/export?format=json", headers=auth).text
    # 删除后重新导入
    client.delete(f"/v1/projects/{project_id}", headers=auth)
    resp = client.post("/v1/decisions/import",
                       json={"project_id": project_id, "payload": exported}, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "imported"


# ---------- 群体决策审议 API ----------

def test_deliberation_api_roundtrip(client, auth, project_id):
    # 1. 创建合成视角档案
    resp = client.post(f"/v1/projects/{project_id}/perspectives", json={
        "name": "成本优先", "dimension_weights": {"cost": 0.6, "value": 0.4},
    }, headers=auth)
    assert resp.status_code == 200, resp.text
    perspective_id = resp.json()["data"]["perspective_id"]
    assert resp.json()["data"]["demographic_inference_used"] is False

    # 2. 建决策并写入选项/偏好/约束
    resp = client.post(f"/v1/projects/{project_id}/decisions",
                       json={"problem": "审议 API 测试"}, headers=auth)
    decision_id = resp.json()["data"]["decision_id"]
    client.patch(f"/v1/decisions/{decision_id}/context", json={
        "options": [
            {"option_id": "O1", "name": "甲", "attributes": {"budget": 8000, "value": 70}},
            {"option_id": "O2", "name": "乙", "attributes": {"budget": 5000, "value": 60}},
        ],
        "preferences": [
            {"preference_id": "P-c", "dimension": "cost", "weight": 0.5, "direction": "min"}
        ],
    }, headers=auth)

    # 3. 创建并运行审议
    resp = client.post(f"/v1/decisions/{decision_id}/deliberations", json={
        "perspective_ids": [perspective_id], "title": "API 审议",
    }, headers=auth)
    assert resp.status_code == 200, resp.text
    deliberation_id = resp.json()["data"]["deliberation_id"]
    resp = client.post(f"/v1/deliberations/{deliberation_id}/run", headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] in ("completed", "degraded")

    # 4. 查询详情、分歧报告、审计
    resp = client.get(f"/v1/deliberations/{deliberation_id}", headers=auth)
    assert resp.status_code == 200
    assert resp.json()["data"]["consensus"]["recommended_option_id"]
    resp = client.get(f"/v1/deliberations/{deliberation_id}/dissent", headers=auth)
    assert resp.json()["data"]["preserved"] is True
    assert resp.json()["data"]["suppressed_count"] == 0
    resp = client.get(f"/v1/deliberations/{deliberation_id}/audit", headers=auth)
    assert len(resp.json()["data"]["events"]) > 0

    # 5. 未认证必须 401
    assert client.get(f"/v1/deliberations/{deliberation_id}").status_code == 401


def test_perspective_api_guards(client, auth, project_id):
    resp = client.post(f"/v1/projects/{project_id}/perspectives", json={"name": "P1"}, headers=auth)
    perspective_id = resp.json()["data"]["perspective_id"]
    # 禁止开启人口统计推测
    resp = client.patch(f"/v1/perspectives/{perspective_id}",
                        json={"demographic_inference_used": True}, headers=auth)
    assert resp.status_code == 400, resp.text
    # 正常修改维度权重
    resp = client.patch(f"/v1/perspectives/{perspective_id}",
                        json={"dimension_weights": {"cost": 0.5}}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["data"]["dimension_weights"]["cost"] == 0.5
    # 删除
    resp = client.delete(f"/v1/perspectives/{perspective_id}", headers=auth)
    assert resp.status_code == 200
