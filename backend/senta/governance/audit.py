"""审计（SDA-GOV-005）：全链路事件，不可静默覆盖或删除。"""

from __future__ import annotations

from typing import Any

from senta.core.events import EventEnvelope, new_trace_id
from senta.storage.base import DocumentRepository


class AuditLog:
    def __init__(self, docs: DocumentRepository) -> None:
        self._docs = docs

    def record(
        self,
        event_type: str,
        actor: str = "system",
        project_id: str | None = None,
        entity_type: str | None = None,
        entity_id: str | None = None,
        payload: dict[str, Any] | None = None,
        trace_id: str | None = None,
    ) -> EventEnvelope:
        envelope = EventEnvelope(
            event_type=event_type,
            actor=actor,
            project_id=project_id,
            entity_type=entity_type,
            entity_id=entity_id,
            payload=payload or {},
            trace_id=trace_id or new_trace_id(),
        )
        from senta.core.hashing import stable_hash

        envelope.payload_hash = stable_hash(envelope.payload)
        self._docs.save("audit_event", envelope.event_id, project_id, envelope.model_dump(mode="json"))
        return envelope

    def list(self, project_id: str | None = None, limit: int = 100) -> list[dict]:
        return self._docs.list("audit_event", project_id=project_id, limit=limit)
