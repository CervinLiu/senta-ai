"""SSE 流式事件（1.0.17，SDA-STREAM-001）：16 类事件 + Last-Event-ID 续传。

事件契约（每个事件必带）：
    event_id / sequence / task_id / session_id / timestamp /
    trace_id / payload_schema_version

断线重连语义：
    - 客户端带 Last-Event-ID（或 ?since_sequence=）重连；
    - 服务端从事件库重放该点之后的事件，**不重新执行任何外部副作用**——
      副作用执行与事件记录分离：执行器按 task_id + idempotency_key 去重，
      重放只是补发已发生的事实；
    - sequence 单调递增，event_id 全局唯一（重放不得产生新 ID）。
"""

from __future__ import annotations

import secrets
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from senta.core.clock import utc_now
from senta.core.hashing import stable_hash
from senta.governance.audit import AuditLog
from senta.storage.base import DocumentRepository

PAYLOAD_SCHEMA_VERSION = "1.0"


class StreamEventType(str, Enum):
    TASK_CREATED = "task.created"
    TASK_CLASSIFIED = "task.classified"
    TASK_STARTED = "task.started"
    TRANSCRIPT_PARTIAL = "transcript.partial"
    TRANSCRIPT_FINAL = "transcript.final"
    MODEL_STARTED = "model.started"
    MODEL_PARTIAL = "model.partial"
    MODEL_COMPLETED = "model.completed"
    DELIBERATION_STARTED = "deliberation.started"
    DELIBERATION_DISSENT = "deliberation.dissent"
    APPROVAL_REQUIRED = "approval.required"
    TOOL_STARTED = "tool.started"
    TOOL_COMPLETED = "tool.completed"
    PROVENANCE_CREATED = "provenance.created"
    TASK_COMPLETED = "task.completed"
    TASK_FAILED = "task.failed"


# 前端可订阅的 16 类事件（需求文档第五节流式接口清单，逐条对齐）
ALL_EVENT_TYPES = tuple(e.value for e in StreamEventType)


class StreamEvent(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    event_id: str
    sequence: int
    task_id: str
    session_id: str = ""
    timestamp: str = ""
    trace_id: str = ""
    payload_schema_version: str = PAYLOAD_SCHEMA_VERSION
    type: str
    payload: dict = Field(default_factory=dict)

    @classmethod
    def create(cls, event_type: str, task_id: str, sequence: int, payload: dict,
               session_id: str = "", trace_id: str = "") -> "StreamEvent":
        return cls(
            event_id=f"EV-{secrets.token_hex(10)}",
            sequence=sequence,
            task_id=task_id,
            session_id=session_id,
            timestamp=utc_now().isoformat(),
            trace_id=trace_id,
            type=str(event_type),
            payload=payload,
        )

    def fingerprint(self) -> str:
        return stable_hash({"type": self.type, "task_id": self.task_id,
                            "payload": self.payload})


class EventStore:
    """任务事件库：append 分配 sequence；since 按 Last-Event-ID/sequence 重放。

    重放只读库，不触发任何执行——"断线重连不重复执行外部副作用"
    的结构保证：执行路径与事件路径分离，本类没有任何执行钩子。
    """

    KIND = "stream_event"

    def __init__(self, docs: DocumentRepository, audit: AuditLog | None = None) -> None:
        self._docs = docs
        self._audit = audit

    def _next_sequence(self, task_id: str) -> int:
        rows = self._docs.list(self.KIND, filters={"task_id": task_id}, limit=10**6)
        return max((int(r.get("sequence", 0)) for r in rows), default=0) + 1

    def append(self, event_type: str, task_id: str, payload: dict,
               session_id: str = "", trace_id: str = "") -> StreamEvent:
        event = StreamEvent.create(event_type, task_id, self._next_sequence(task_id),
                                   payload, session_id=session_id, trace_id=trace_id)
        self._docs.save(self.KIND, event.event_id, None, event.model_dump(mode="json"))
        return event

    def since(self, task_id: str, last_event_id: str = "",
              since_sequence: int = 0) -> list[StreamEvent]:
        """取 last_event_id 之后（或 since_sequence 之后）的事件，按 sequence 升序。"""
        rows = self._docs.list(self.KIND, filters={"task_id": task_id}, limit=10**6)
        events = [StreamEvent.model_validate(r) for r in rows]
        events.sort(key=lambda e: e.sequence)
        if last_event_id:
            for idx, event in enumerate(events):
                if event.event_id == last_event_id:
                    return events[idx + 1:]
            # 未知 ID（流被截断/客户端持有陈旧 ID）：从头补发，客户端按 event_id 去重
            return events
        if since_sequence:
            return [e for e in events if e.sequence > since_sequence]
        return events

    def latest(self, task_id: str) -> StreamEvent | None:
        events = self.since(task_id)
        return events[-1] if events else None

    def count(self, task_id: str) -> int:
        return len(self.since(task_id))
