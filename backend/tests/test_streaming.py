"""SSE 流式事件测试（1.0.17，SDA-STREAM-001）。

覆盖需求点名的两项流式测试与契约不变性：
- 流式 partial/final 事件顺序正确（sequence 单调递增，final 收尾）
- SSE 断线重连不重复执行（Last-Event-ID 续传只补发，不重执行）
- 16 类事件白名单与需求文档逐条对齐
- 归属闸：跨用户不得读取他人任务的事件流
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config
from senta.governance.audit import AuditLog
from senta.storage.base import MemoryStorageAdapter
from senta.streaming.events import ALL_EVENT_TYPES, EventStore, StreamEvent

# 需求文档第五节流式接口清单（16 类，逐条对齐，不得增删）
REQUIREMENT_EVENT_TYPES = (
    "task.created", "task.classified", "task.started",
    "transcript.partial", "transcript.final",
    "model.started", "model.partial", "model.completed",
    "deliberation.started", "deliberation.dissent",
    "approval.required",
    "tool.started", "tool.completed",
    "provenance.created",
    "task.completed", "task.failed",
)


@pytest.fixture
def store():
    storage = MemoryStorageAdapter()
    return EventStore(storage.docs(), AuditLog(storage.docs()))


@pytest.fixture
def client():
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    config["isolation"] = {"workspace_root": "/tmp/sda-test-workspace",
                           "user_header": "X-User-Id"}
    return TestClient(create_app(config))


@pytest.fixture
def alice_headers():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "t1", "X-User-Id": "alice"}


@pytest.fixture
def bob_headers():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "t1", "X-User-Id": "bob"}


def _create_task(client, headers) -> str:
    resp = client.post("/v1/isolation/tasks",
                       json={"session_id": "S-stream", "intent": "流式事件验证",
                             "project_id": "P-stream"},
                       headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]["task_id"]


# ---------- 1 事件契约与白名单 ----------

def test_event_whitelist_matches_requirement():
    assert set(ALL_EVENT_TYPES) == set(REQUIREMENT_EVENT_TYPES)
    assert len(REQUIREMENT_EVENT_TYPES) == 16


def test_event_contract_fields(store):
    event = store.append("task.created", "T-1", {"intent": "测试"},
                         session_id="S-1", trace_id="TR-1")
    assert event.sequence == 1
    assert event.event_id and event.task_id == "T-1"
    assert event.session_id == "S-1" and event.trace_id == "TR-1"
    assert event.timestamp and event.payload_schema_version == "1.0"
    # 每个事件都能完整序列化（前端 DTO 直接消费）
    dumped = event.model_dump(mode="json")
    for key in ("event_id", "sequence", "task_id", "session_id", "timestamp",
                "trace_id", "payload_schema_version", "type", "payload"):
        assert key in dumped


# ---------- 2 partial/final 顺序 ----------

def test_partial_final_event_order(store):
    store.append("task.created", "T-2", {})
    store.append("task.started", "T-2", {})
    store.append("transcript.partial", "T-2", {"text": "今天开"})
    store.append("transcript.partial", "T-2", {"text": "今天开会"})
    store.append("transcript.final", "T-2", {"text": "今天开会讨论预算"})
    store.append("model.partial", "T-2", {"delta": "…"})
    store.append("task.completed", "T-2", {})

    events = store.since("T-2")
    sequences = [e.sequence for e in events]
    assert sequences == sorted(sequences) == list(range(1, 8))
    # final 转写必须排在所有 partial 之后
    partial_idx = [i for i, e in enumerate(events) if e.type == "transcript.partial"]
    final_idx = next(i for i, e in enumerate(events) if e.type == "transcript.final")
    assert max(partial_idx) < final_idx
    # completed 收尾
    assert events[-1].type == "task.completed"


def test_sequence_monotonic_under_many_appends(store):
    for i in range(50):
        event = store.append("model.partial", "T-3", {"i": i})
        assert event.sequence == i + 1
    assert store.count("T-3") == 50


# ---------- 3 断线重连不重复执行 ----------

def test_replay_is_pure_read_no_reexecution(store):
    """重放是纯读操作：同一 Last-Event-ID 重复拉取，事件 ID 不新生、数量不变。"""
    e1 = store.append("task.started", "T-4", {"step": 1})
    e2 = store.append("model.partial", "T-4", {"delta": "a"})
    e3 = store.append("task.completed", "T-4", {})

    first = store.since("T-4", last_event_id=e1.event_id)
    second = store.since("T-4", last_event_id=e1.event_id)
    assert [e.event_id for e in first] == [e2.event_id, e3.event_id]
    assert [e.event_id for e in second] == [e.event_id for e in first]
    assert store.count("T-4") == 3  # 重放不产生新事件

    # 结构性保证：EventStore 无任何执行/副作用钩子（无 send/invoke/exec 方法）
    for forbidden in ("execute", "invoke", "send", "run", "trigger", "dispatch"):
        assert not hasattr(store, forbidden), f"EventStore 不应有 {forbidden} 钩子"


def test_unknown_last_event_id_returns_full_stream(store):
    store.append("task.started", "T-5", {})
    events = store.since("T-5", last_event_id="EV-does-not-exist")
    assert len(events) == 1  # 未知 ID：从头给，客户端自行去重


# ---------- 4 API 层：SSE 续传 + 归属闸 + 白名单 ----------

def test_api_sse_resume_from_last_event_id(client, alice_headers):
    task_id = _create_task(client, alice_headers)
    posted = []
    for i, etype in enumerate(("task.created", "task.started", "model.partial",
                               "model.completed", "task.completed")):
        resp = client.post(f"/v1/isolation/tasks/{task_id}/events",
                           json={"type": etype, "payload": {"i": i},
                                 "session_id": "S-stream"},
                           headers=alice_headers)
        assert resp.status_code == 201, resp.text
        posted.append(resp.json()["data"]["event_id"])

    # 全量拉取：五帧齐全
    full = client.get(f"/v1/isolation/tasks/{task_id}/events", headers=alice_headers)
    assert full.status_code == 200
    assert full.headers["content-type"].startswith("text/event-stream")
    assert full.text.count("event: ") == 5

    # 断线重连：Last-Event-ID 续传只补发后续帧
    resumed = client.get(f"/v1/isolation/tasks/{task_id}/events",
                         headers={**alice_headers, "Last-Event-ID": posted[1]})
    assert resumed.status_code == 200
    body = resumed.text
    assert body.count("event: ") == 3
    assert posted[0] not in body and posted[1] not in body
    for event_id in posted[2:]:
        assert event_id in body
    # 重连不重复执行：再拉一次结果一致（无新 event_id）
    again = client.get(f"/v1/isolation/tasks/{task_id}/events",
                       headers={**alice_headers, "Last-Event-ID": posted[1]})
    assert again.text == body


def test_api_sse_since_sequence_query(client, alice_headers):
    task_id = _create_task(client, alice_headers)
    for etype in ("task.created", "task.started", "task.completed"):
        client.post(f"/v1/isolation/tasks/{task_id}/events",
                    json={"type": etype, "payload": {}}, headers=alice_headers)
    resp = client.get(f"/v1/isolation/tasks/{task_id}/events",
                      params={"since_sequence": 1}, headers=alice_headers)
    assert resp.status_code == 200
    assert resp.text.count("event: ") == 2


def test_api_sse_cross_user_denied(client, alice_headers, bob_headers):
    task_id = _create_task(client, alice_headers)
    client.post(f"/v1/isolation/tasks/{task_id}/events",
                json={"type": "task.started", "payload": {}}, headers=alice_headers)
    resp = client.get(f"/v1/isolation/tasks/{task_id}/events", headers=bob_headers)
    assert resp.status_code == 403
    body = resp.json()
    # 新信封六字段
    assert body["ok"] is False and body["data"] is None
    assert body["error"]["code"] and body["api_version"] == "v1"
    assert body["trace_id"] and body["request_id"]


def test_api_event_whitelist_rejects_unknown(client, alice_headers):
    task_id = _create_task(client, alice_headers)
    resp = client.post(f"/v1/isolation/tasks/{task_id}/events",
                       json={"type": "bogus.event", "payload": {}},
                       headers=alice_headers)
    assert resp.status_code == 400, resp.text  # validation_error → 400（senta 错误码约定）
    body = resp.json()
    assert body["ok"] is False and body["data"] is None
    assert body["api_version"] == "v1"
    assert body["error"]["code"] == "validation_error"
    # 白名单随错误 details 出口，前端可直接渲染可选事件类型
    assert set(body["error"]["details"]["allowed"]) == set(REQUIREMENT_EVENT_TYPES)


def test_api_events_cross_user_post_denied(client, alice_headers, bob_headers):
    task_id = _create_task(client, alice_headers)
    resp = client.post(f"/v1/isolation/tasks/{task_id}/events",
                       json={"type": "task.started", "payload": {}},
                       headers=bob_headers)
    assert resp.status_code == 403
    assert resp.json()["error"]["code"]
