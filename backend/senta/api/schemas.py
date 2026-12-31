"""公共 Schema 清单（GET /v1/schemas/{name}）。"""

from __future__ import annotations

from senta.conversation.schemas import ChatReply, ExtractionItem, ExtractionResult
from senta.domain.context import DecisionContext


def _decision_context_schema() -> dict:
    return DecisionContext.model_json_schema()


SCHEMA_REGISTRY = {
    "decision_context": _decision_context_schema,
    "extraction_result": lambda: ExtractionResult.model_json_schema(),
    "extraction_item": lambda: ExtractionItem.model_json_schema(),
    "chat_reply": lambda: ChatReply.model_json_schema(),
}
