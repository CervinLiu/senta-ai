"""模型能力标签。业务层只请求能力，不请求供应商/模型名（核心原则 2）。"""

from __future__ import annotations

from enum import Enum


class Capability(str, Enum):
    FAST_CHAT = "fast_chat"
    STRUCTURED_EXTRACT = "structured_extract"
    LONG_CONTEXT = "long_context"
    DEEP_REASONING = "deep_reasoning"
    VISION = "vision"
    SPEECH = "speech"
    EMBEDDING = "embedding"
    RERANK = "rerank"
    REVIEW = "review"
    TOOL_CALLING = "tool_calling"
    LOW_COST = "low_cost"
    LOCAL_ONLY = "local_only"


ALL_CAPABILITIES = [c.value for c in Capability]
