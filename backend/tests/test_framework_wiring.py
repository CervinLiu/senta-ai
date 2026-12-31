"""2026-11-08 第三轮：把可接的预留接口真正接进主链的回归。

这里测的不是 `framework/extensions.py` 里的函数本身（test_framework_2_0_0.py 已覆盖），
而是「产品路径里到底有没有用到它」——接口存在不等于功能可用，所以每条都从
HTTP 端点进去，断言输出里确实带上了对应字段。
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.api.hosted import create_hosted_app
from senta.core.config import load_config


@pytest.fixture
def client():
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


@pytest.fixture
def auth():
    return {"X-API-Key": "test-key"}


@pytest.fixture
def scored_decision(client, auth):
    """建一个真正算出分数的决策：没有方案就没有 score_rows，测不出 support_meaning。"""
    pid = client.post("/v1/projects", json={"name": "接线测试"}, headers=auth).json()["data"]["project_id"]
    did = client.post(f"/v1/projects/{pid}/decisions",
                      json={"problem": "办讲座还是市集"}, headers=auth).json()["data"]["decision_id"]
    client.patch(f"/v1/decisions/{did}/context", json={
        "options": [
            {"option_id": "O1", "name": "讲座",
             "attributes": {"budget": 4000, "value": 60, "risk": 20, "feasibility": 90}},
            {"option_id": "O2", "name": "市集",
             "attributes": {"budget": 9000, "value": 90, "risk": 40, "feasibility": 80}},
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
    client.post(f"/v1/decisions/{did}/understand", json={"approved": True}, headers=auth)
    client.post(f"/v1/decisions/{did}/evaluate", headers=auth)
    return pid, did


def _export_json(client, auth, decision_id) -> dict:
    resp = client.get(f"/v1/decisions/{decision_id}/export", headers=auth)
    assert resp.status_code == 200, resp.text
    return json.loads(resp.text)


# ── F15.1 / F15.2：分数带含义，且资料/假设/未知分开写 ──

def test_support_meaning_reaches_export(client, auth, scored_decision):
    _, did = scored_decision
    data = _export_json(client, auth, did)
    rows = data["result"]["score_rows"]
    assert rows, "没有评分行，说明 evaluate 没产出结果"
    for row in rows:
        meaning = row["support_meaning"]
        assert meaning["is_probability"] is False
        assert "相对" in meaning["meaning"]
        assert meaning["data_basis"], "资料依据不得为空字符串"
        # F15.2：三项独立成字段，而不是挤在一句 note 里
        assert {"data_basis", "assumptions", "unknowns_that_could_flip"} <= set(meaning)


# ── F25.4：导出即自带「不承诺零幻觉」 ──

def test_disclaimer_travels_with_archive(client, auth, scored_decision):
    _, did = scored_decision
    assert "不承诺零幻觉" in _export_json(client, auth, did)["disclaimer"]
    md = client.get(f"/v1/decisions/{did}/export?format=markdown", headers=auth).text
    assert "不承诺零幻觉" in md
    assert "SDA 2.0.0" in md  # 版本口径不再停留在 1.0


# ── F33.2：档案章节核对表，缺的如实说缺 ──

def test_archive_check_lists_present_and_empty(client, auth, scored_decision):
    _, did = scored_decision
    check = _export_json(client, auth, did)["archive_check"]
    assert len(check["sections"]) == 12
    assert "候选方案" in check["present"]
    assert "推荐" in check["present"]
    # 没做执行计划就该在 empty 里，而不是假装导全了
    assert "执行计划" in check["empty"]
    assert check["present"] and check["empty"]
    assert "不是导出时遗漏" in check["note"]


# ── F35.3：删除必须告知保留范围 ──

def test_delete_project_returns_retention_notice(client, auth, scored_decision):
    pid, _ = scored_decision
    body = client.delete(f"/v1/projects/{pid}", headers=auth).json()
    notice = body["data"]["notice"]
    assert body["data"]["deleted"] == pid
    assert notice["retained"] == {
        "backup": True, "audit_event": True, "deliberation_audit_event": True,
    }
    assert "保留" in notice["message"]


# ── F33.5：人类交接返回状态与续接说明 ──

def test_human_handoff_carries_resume_note(client, auth, scored_decision):
    _, did = scored_decision
    plan_id = client.post(f"/v1/decisions/{did}/plan", headers=auth).json()["data"]["plan_id"]
    task_id = client.get(f"/v1/plans/{plan_id}", headers=auth).json()["data"]["tasks"][0]["task_id"]
    resp = client.post(f"/v1/tasks/{plan_id}/{task_id}/execute",
                       json={"executor": "human"}, headers=auth)
    body = resp.json()["data"]
    assert body["status"] == "pending_human"
    handoff = body["handoff"]
    assert handoff["decision_id"] == did
    assert handoff["current_stage"] == "execution_handoff"
    assert "续接" in handoff["resume_instruction"]
    assert len(handoff["sections_expected"]) == 12


# ── F29.2：按能力选连接器（接进执行器类，但尚无业务路径默认调用） ──

def test_invoke_by_capability_reports_no_match_instead_of_guessing():
    from senta.connectors import ToolInvoker, build_default_registry

    registry, _, _ = build_default_registry()
    invoker = ToolInvoker(registry)
    out = invoker.invoke_by_capability("capability-that-does-not-exist", {})
    assert out["status"] == "no_match"
    assert out["capability"] == "capability-that-does-not-exist"


def test_invoke_by_capability_picks_a_real_connector():
    from senta.connectors import ToolInvoker, build_default_registry

    registry, _, _ = build_default_registry()
    invoker = ToolInvoker(registry, external_execution_allowed=True)
    caps = registry.list_capabilities()
    capability = next(c for c in caps for _ in (c.get("capabilities") or []))
    capability = (capability.get("capabilities") or [None])[0]
    if not capability:
        pytest.skip("默认注册表里没有声明能力的连接器")
    out = invoker.invoke_by_capability(capability, {"demo": True}, approved=True)
    assert out["selected_by"] == "capability"
    assert out["selection"]["selected"]


# ── F34.3 / F18.3 / F31.3：扩展注册表与角色绑定向客户可查 ──

@pytest.fixture
def hosted():
    config = load_config("test", apply_env=False)
    config["profile"] = "production"
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "offline-framework-wiring-key"
    config["auth"]["token_secret"] = "offline-framework-wiring-signing-secret-not-live"
    # 注册一个只在本机回环地址上的适配器：只验证「注册表接线」，不会发出任何请求。
    config["models"].update(enabled=True, fallback_order=[], cache_enabled=False, providers=[{
        "name": "deepseek", "provider": "deepseek", "enabled": True,
        "protocol": "openai_compat", "request_profile": "deepseek",
        "base_url": "http://127.0.0.1:9", "api_key": "offline-wiring-test-key",
        "chat_model": "deepseek-flash",
    }])
    config["client"] = {"monthly_allowance_cny": 100, "daily_tasks": 12}
    config["isolation"]["voice"] = {"local_enabled": False, "cloud_enabled": False}
    frontend = Path(os.getenv("SENTA_FRONTEND_DIR", str(Path(__file__).resolve().parents[2] / "frontend")))
    if not (frontend / "index.html").exists():
        pytest.skip("hosted frontend not present in framework-only layout")
    app = create_hosted_app(config=config, frontend_dir=frontend)
    with TestClient(app) as c:
        yield c


def test_framework_endpoint_exposes_coverage_and_gaps(hosted):
    token = hosted.post("/api/client/bootstrap", json={}).json()["data"]["access_token"]
    data = hosted.get("/api/client/framework",
                      headers={"Authorization": "Bearer " + token}).json()["data"]
    by_status = data["coverage"]["by_status"]
    assert by_status["未实现/占位"] == 0
    assert data["coverage"]["total_items"] == len(data["gaps"]["partial"]) + len(data["gaps"]["reserved"]) \
        + len(data["gaps"]["external"]) + by_status["已实现"]
    assert "F25.4" not in data["gaps"]["reserved"]  # 已接主链的不该再出现在预留里
    assert "F07.3" in data["gaps"]["reserved"]      # 外部链接读取仍如实留在预留


def test_extension_registry_is_wired_not_just_defined(hosted):
    token = hosted.post("/api/client/bootstrap", json={}).json()["data"]["access_token"]
    data = hosted.get("/api/client/framework",
                      headers={"Authorization": "Bearer " + token}).json()["data"]
    totals = data["extensions"]["totals"]
    assert totals["model"] >= 1
    assert totals["connector"] >= 1
    assert totals["executor"] == 2
    statuses = {e["name"]: e["status"] for e in data["extensions"]["kinds"]["model"]}
    # 已配置但没发过真实请求，就不能写 bound
    assert set(statuses.values()) == {"configured_unverified"}


def test_roles_snapshot_lists_missing_bindings(hosted):
    token = hosted.post("/api/client/bootstrap", json={}).json()["data"]["access_token"]
    roles = hosted.get("/api/client/framework",
                       headers={"Authorization": "Bearer " + token}).json()["data"]["roles"]
    assert roles["bindings"]["reasoning"]["adapter_name"] == "deepseek"
    assert "reasoning" not in roles["missing"]
    assert "critic" in roles["missing"]  # 没绑就列出来，不静默
    assert len(roles["missing"]) >= 10
