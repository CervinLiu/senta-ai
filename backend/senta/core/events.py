"""事件与追踪模型：trace_id 贯穿全链路；审计事件不可静默覆盖。"""

from __future__ import annotations

import secrets
from typing import Any

from pydantic import BaseModel, Field

from senta.core.clock import utc_now


def new_trace_id() -> str:
    return secrets.token_hex(8)


class EventEnvelope(BaseModel):
    """内部/外部事件统一信封。审计表按此结构持久化。"""

    event_id: str = Field(default_factory=lambda: secrets.token_hex(12))
    trace_id: str = Field(default_factory=new_trace_id)
    event_type: str
    occurred_at: str = Field(default_factory=lambda: utc_now().isoformat())
    actor: str = "system"  # user:<id> | model:<capability> | rule | connector:<id>
    project_id: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    payload_hash: str | None = None
    schema_version: str = "1.0"
