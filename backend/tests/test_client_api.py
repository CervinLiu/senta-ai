"""Customer delivery API regression tests.

These tests deliberately assemble ``create_app(test_config)`` with the client router
and ClientJobService.  FakeGateway is the only model boundary: no provider transport,
real credential, or live HTTP call is used here.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import threading
import time

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.api.client import router as client_router
from senta.api.client_jobs import ClientJobService
from senta.auth.identities import ALL_SCOPES, IdentityType, Principal
from senta.core.config import load_config
from senta.models.base import ModelResponse


class FakeGateway:
    """Explicit offline-only gateway; records the public business-call contract."""

    def __init__(self) -> None:
        self.adapters = {"deepseek": object(), "kimi": object()}
        self.calls: list[dict] = []
        self.fail_capabilities: set[str] = set()
        self.chat_extraction: dict = {}
        self.block_structured = False
        self.started = threading.Event()
        self.release = threading.Event()
        self.release.set()

    def chat(self, capability, messages, json_schema=None, validator=None,
             max_retries=0, adapter=None, allow_fallback=True, **kwargs):
        call = {
            "capability": capability,
            "messages": messages,
            "json_schema": json_schema,
            "max_retries": max_retries,
            "adapter": adapter,
            "allow_fallback": allow_fallback,
            "max_tokens": kwargs.get("max_tokens"),
            "metadata": dict(kwargs.get("metadata") or {}),
        }
        self.calls.append(call)
        if capability in self.fail_capabilities:
            raise RuntimeError(f"offline fake failure: {capability}")
        if capability == "structured_extract" and "reply" in (json_schema or {}).get("properties", {}):
            if self.block_structured:
                self.started.set()
                assert self.release.wait(5), "test must explicitly release fake model call"
            parsed = {"reply": "这是离线测试回复", "extraction": self.chat_extraction}
        elif "summary" in (json_schema or {}).get("properties", {}):
            parsed = {
                "summary": "离线比较说明", "recommendation": None,
                "option_analysis": [], "assumptions": [], "questions": [], "evidence_refs": [],
            }
        else:
            parsed = {
                "stance": "support", "top_option_id": "O1", "scores": {"O1": 1},
                "reasoning": ["离线审议响应"], "concerns": [],
            }
        return parsed, ModelResponse(
            content=str(parsed), parsed=parsed, adapter=adapter or "fake",
            provider=adapter or "fake", model=f"offline-{adapter or 'model'}",
            input_tokens=11, output_tokens=7, cost_cny=0.123,
        )


@pytest.fixture()
def customer_app():
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = ""
    config.setdefault("auth", {})["token_secret"] = "client-api-offline-secret"
    config["client"] = {"daily_tasks": 12, "monthly_allowance_cny": 10.0}
    app = create_app(config)
    fake = FakeGateway()
    app.state.gateway = fake
    app.state.orchestrator.gateway = fake
    app.state.client_jobs = ClientJobService(app)
    # Hosted code owns fingerprint comparison. This injected callable stands in for
    # that state-only contract and does not expose or read a provider key.
    app.state.provider_status = lambda name: {
        "verification_status": "verified",
        "current_key_checked": True,
        "model": f"offline-{name}",
        "last_checked": "2026-10-27T00:00:00Z",
    }
    app.include_router(client_router, prefix="/v2")
    try:
        with TestClient(app) as test_client:
            yield test_client, app, fake
    finally:
        app.state.client_jobs.close()


def _bootstrap(client: TestClient) -> dict:
    response = client.post("/v2/api/client/bootstrap", json={})
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _headers(pair: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {pair['access_token']}"}


def _project_and_conversation(client: TestClient, headers: dict[str, str]) -> tuple[str, str]:
    project = client.post("/v2/projects", json={"name": "客户离线项目"}, headers=headers)
    assert project.status_code == 200, project.text
    project_id = project.json()["data"]["project_id"]
    conversation = client.post(f"/v2/projects/{project_id}/conversations", json={"title": "客户会话"}, headers=headers)
    assert conversation.status_code == 200, conversation.text
    return project_id, conversation.json()["data"]["conversation_id"]


def _wait_task(client: TestClient, headers: dict[str, str], task_id: str, timeout: float = 6.0) -> dict:
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/v2/api/client/tasks/{task_id}", headers=headers)
        assert response.status_code == 200, response.text
        last = response.json()["data"]
        if last["status"] in {"completed", "failed", "cancelled"}:
            return last
        time.sleep(0.02)
    raise AssertionError(f"task did not settle: {last}")


def _confirmed_decision(client: TestClient, headers: dict[str, str], project_id: str, conversation_id: str) -> str:
    response = client.post(
        f"/v2/projects/{project_id}/decisions",
        json={"problem": "在两个预算方案中选择", "conversation_id": conversation_id}, headers=headers,
    )
    assert response.status_code == 200, response.text
    decision_id = response.json()["data"]["decision_id"]
    patched = client.patch(f"/v2/decisions/{decision_id}/context", json={
        "options": [
            {"option_id": "O1", "name": "方案一", "attributes": {"cost": 100, "value": 90}},
            {"option_id": "O2", "name": "方案二", "attributes": {"cost": 80, "value": 70}},
        ],
        "preferences": [
            {"preference_id": "P1", "dimension": "value", "weight": 0.6, "direction": "max"},
            {"preference_id": "P2", "dimension": "cost", "weight": 0.4, "direction": "min"},
        ],
    }, headers=headers)
    assert patched.status_code == 200, patched.text
    confirmed = client.post(f"/v2/decisions/{decision_id}/understand", json={"approved": True}, headers=headers)
    assert confirmed.status_code == 200, confirmed.text
    return decision_id


def test_bootstrap_customer_scopes_capabilities_and_singleflight_refresh(customer_app):
    client, app, _fake = customer_app
    pair = _bootstrap(client)
    principal = app.state.token_service.verify_access(pair["access_token"])
    assert principal.scopes == frozenset({"sda:read", "sda:write"})
    assert "admin" not in " ".join(principal.scopes)

    # Regression for direct get_principal(... Header default ...) invocation: bearer
    # must work for the client surface, not be misread as a truthy X-API-Key Header.
    capabilities = client.get("/v2/api/client/capabilities", headers=_headers(pair))
    assert capabilities.status_code == 200, capabilities.text
    assert capabilities.json()["data"]["models"]["deepseek"] == "verified"
    assert capabilities.json()["data"]["chat"] == "verified"

    admin_pair = app.state.token_service.issue(Principal(
        identity_type=IdentityType.ADMIN, identity_id="admin-only-test", tenant_id="admin-test",
        scopes=frozenset(ALL_SCOPES),
    ))
    assert client.get("/v2/api/client/capabilities", headers=_headers({
        "access_token": admin_pair.access_token,
    })).status_code == 403
    assert client.post("/v2/api/client/refresh", json={
        "refresh_token": admin_pair.refresh_token,
    }).status_code == 403

    def refresh_once():
        return client.post("/v2/api/client/refresh", json={"refresh_token": pair["refresh_token"]}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(lambda _ignored: refresh_once(), range(2)))
    assert statuses == [200, 401], "one refresh generation wins and replay revokes the family"


def test_customer_tenant_isolation_task_access_workspace_versions_and_report(customer_app):
    client, _app, fake = customer_app
    owner = _headers(_bootstrap(client))
    project_id, conversation_id = _project_and_conversation(client, owner)
    decision_id = _confirmed_decision(client, owner, project_id, conversation_id)

    # A chat produces persistent raw user/assistant messages; model output is offline.
    chat = client.post(f"/v2/api/client/chat/{conversation_id}", json={
        "content": "我还在犹豫，预算必须可控", "idempotency_key": "workspace-message",
    }, headers=owner)
    assert chat.status_code == 202, chat.text
    task = _wait_task(client, owner, chat.json()["data"]["task_id"])
    assert task["status"] == "completed"
    assert task["result"]["usage"]["actual_cost_cny"] == 0.123

    compare = client.post(f"/v2/api/client/compare/{decision_id}", json={
        "mode": "quick", "idempotency_key": "workspace-compare",
    }, headers=owner)
    assert compare.status_code == 202, compare.text
    comparison = _wait_task(client, owner, compare.json()["data"]["task_id"])
    assert comparison["status"] == "completed"

    workspace = client.get(f"/v2/api/client/workspace/{project_id}?conversation_id={conversation_id}", headers=owner)
    assert workspace.status_code == 200, workspace.text
    payload = workspace.json()["data"]
    assert any(message["role"] == "user" and "预算必须可控" in message["content"] for message in payload["messages"])
    entry = next(item for item in payload["results"] if item["decision_id"] == decision_id)
    assert entry["currentDecisionResult"] is not None
    assert entry["analysis_summary"] == "离线比较说明"
    assert payload["analysis_bydecision"][decision_id]["model_analysis"]["summary"] == "离线比较说明"

    versions = client.get(f"/v2/api/client/decisions/{decision_id}/versions", headers=owner)
    assert versions.status_code == 200, versions.text
    snapshots = versions.json()["data"]["versions"]
    assert snapshots and snapshots[-1]["context"]["decision_id"] == decision_id
    report = client.get(f"/v2/api/client/decisions/{decision_id}/report", headers=owner)
    assert report.status_code == 200, report.text
    assert report.json()["data"]["report"]["analysis_summary"] == "离线比较说明"

    preference = client.patch(f"/v2/api/client/projects/{project_id}/preferences", json={"profile_enabled": False}, headers=owner)
    assert preference.status_code == 200
    assert preference.json()["data"]["profile_enabled"] is False
    assert client.get(f"/v2/api/client/workspace/{project_id}", headers=owner).json()["data"]["profile"] is None

    outsider = _headers(_bootstrap(client))
    assert client.get(f"/v2/api/client/workspace/{project_id}", headers=outsider).status_code == 403
    assert client.get(f"/v2/api/client/tasks/{task['task_id']}", headers=outsider).status_code == 403
    assert fake.calls, "FakeGateway only records offline test calls"


def test_chat_failure_keeps_original_draft_and_channel_validation(customer_app):
    client, app, fake = customer_app
    headers = _headers(_bootstrap(client))
    project_id, conversation_id = _project_and_conversation(client, headers)
    draft = client.post(f"/v2/projects/{project_id}/decisions", json={
        "problem": "原始草稿问题", "conversation_id": conversation_id,
    }, headers=headers)
    decision_id = draft.json()["data"]["decision_id"]

    invalid_channel = client.post(f"/v2/api/client/chat/{conversation_id}", json={
        "content": "测试", "channel": "arbitrary-channel",
    }, headers=headers)
    assert invalid_channel.status_code == 400

    fake.fail_capabilities.add("structured_extract")
    failed = client.post(f"/v2/api/client/chat/{conversation_id}", json={
        "content": "这次离线模型将失败", "idempotency_key": "failure-keeps-draft",
    }, headers=headers)
    assert failed.status_code == 202, failed.text
    settled = _wait_task(client, headers, failed.json()["data"]["task_id"])
    assert settled["status"] == "failed"
    context = app.state.kernel.get_decision(decision_id)
    assert context.problem == "原始草稿问题"
    assert str(context.status) == "draft"


def test_cached_extractor_preserves_explicit_numeric_candidate_and_fact_as_unconfirmed(customer_app):
    client, app, fake = customer_app
    headers = _headers(_bootstrap(client))
    project_id, conversation_id = _project_and_conversation(client, headers)
    decision = client.post(f"/v2/projects/{project_id}/decisions", json={
        "problem": "选择预算方案", "conversation_id": conversation_id,
    }, headers=headers)
    decision_id = decision.json()["data"]["decision_id"]
    fake.chat_extraction = {
        "problem": "选择预算方案",
        "items": [
            {"kind": "option", "statement": "方案A预算500元",
             "detail": {"name": "方案A", "attributes": {"budget": 500}}, "confidence": 0.9},
            {"kind": "fact", "statement": "报价是500元", "detail": {}, "confidence": 0.9},
        ],
    }
    submitted = client.post(f"/v2/api/client/chat/{conversation_id}", json={
        "content": "方案A预算500元，报价是500元", "idempotency_key": "candidate-fact",
    }, headers=headers)
    assert submitted.status_code == 202, submitted.text
    assert _wait_task(client, headers, submitted.json()["data"]["task_id"])["status"] == "completed"
    context = app.state.kernel.get_decision(decision_id)
    assert str(context.status) == "understood", "聊天抽取只能留在确认门前的候选层"
    assert context.options[0].attributes["budget"] == 500
    assert context.options[0].provenance["candidate_status"] == "pending_confirmation"
    assert context.facts[0].source_ids[0].startswith("conversation:M-"), "事实必须回链真实用户消息"


def test_idempotency_target_singleflight_cancel_and_integer_quota(customer_app):
    client, app, fake = customer_app
    quota_types: list[tuple[str, type, type]] = []

    def integer_quota(key, amount, limit, ttl_seconds):
        quota_types.append((key, type(amount), type(limit)))
        assert isinstance(amount, int) and not isinstance(amount, bool)
        assert isinstance(limit, int) and not isinstance(limit, bool)
        return True

    # Memory adapter's explicit probe emulates the MySQL integer-only contract.
    app.state.kernel.storage.consume_quota = integer_quota
    headers = _headers(_bootstrap(client))
    project_id, conversation_id = _project_and_conversation(client, headers)
    fake.block_structured = True
    fake.release.clear()
    first = client.post(f"/v2/api/client/chat/{conversation_id}", json={
        "content": "请慢一点处理", "idempotency_key": "same-request",
    }, headers=headers)
    assert first.status_code == 202, first.text
    task_id = first.json()["data"]["task_id"]
    assert fake.started.wait(2)

    duplicate = client.post(f"/v2/api/client/chat/{conversation_id}", json={
        "content": "请慢一点处理", "idempotency_key": "same-request",
    }, headers=headers)
    assert duplicate.status_code == 202
    assert duplicate.json()["data"]["task_id"] == task_id
    # Different content must be rejected, not falsely accepted as the first task.
    overlapping = client.post(f"/v2/api/client/chat/{conversation_id}", json={
        "content": "不同幂等键也不能并发收费", "idempotency_key": "other-request",
    }, headers=headers)
    assert overlapping.status_code == 400
    assert overlapping.json()["error"]["details"]["accepted"] is False
    assert overlapping.json()["error"]["details"]["active_task_id"] == task_id
    replay = client.post(f"/v2/api/client/chat/{conversation_id}", json={
        "content": "请慢一点处理", "idempotency_key": "new-key-same-content",
    }, headers=headers)
    assert replay.status_code == 202
    assert replay.json()["data"]["task_id"] == task_id
    assert len([call for call in fake.calls if call["capability"] == "structured_extract"]) == 1

    cancelled = client.post(f"/v2/api/client/tasks/{task_id}/cancel", headers=headers)
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["data"]["status"] == "cancel_requested", "in-flight provider call is not falsely cancelled"
    fake.release.set()
    assert _wait_task(client, headers, task_id)["status"] == "cancelled"
    assert any(key.startswith("client-month-reserve-micros:") and amount is int and limit is int
               for key, amount, limit in quota_types)


def test_quick_compare_confirmation_gate_and_deep_metadata_is_integer(customer_app):
    client, _app, fake = customer_app
    headers = _headers(_bootstrap(client))
    project_id, conversation_id = _project_and_conversation(client, headers)
    draft = client.post(f"/v2/projects/{project_id}/decisions", json={"problem": "尚未确认"}, headers=headers)
    draft_id = draft.json()["data"]["decision_id"]
    gate = client.post(f"/v2/api/client/compare/{draft_id}", json={"mode": "quick"}, headers=headers)
    assert gate.status_code == 400
    assert not fake.calls

    decision_id = _confirmed_decision(client, headers, project_id, conversation_id)
    deep = client.post(f"/v2/api/client/compare/{decision_id}", json={
        "mode": "deep", "reasoning_effort": "low", "idempotency_key": "deep-metadata",
    }, headers=headers)
    assert deep.status_code == 202, deep.text
    settled = _wait_task(client, headers, deep.json()["data"]["task_id"], timeout=10)
    assert settled["status"] == "completed", settled
    deep_calls = [call for call in fake.calls if call["capability"] in {"deep_reasoning", "review"}]
    assert deep_calls
    assert all(call["allow_fallback"] is False and call["max_retries"] == 0 for call in deep_calls)
    assert all(call["max_tokens"] == 4096 and isinstance(call["max_tokens"], int) for call in deep_calls)
    assert all(call["metadata"]["project_id"] == project_id for call in deep_calls)
    assert all(call["metadata"]["tenant_id"] and call["metadata"]["reasoning_effort"] == "low" for call in deep_calls)
