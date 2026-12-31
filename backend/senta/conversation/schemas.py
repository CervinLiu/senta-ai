"""聊天结构化输出的 Schema（SDA-GOV-003 结构化输出校验的契约）。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ExtractionItem(BaseModel):
    """从自然语言提取的一个上下文条目。"""

    kind: str = Field(description="goal | preference | constraint | unknown | option | fact")
    statement: str
    detail: dict = Field(default_factory=dict)
    # 约束专用：hard | soft；偏好专用：dimension/weight/direction
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class ExtractionResult(BaseModel):
    problem: str | None = None
    items: list[ExtractionItem] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)
    emotional_note: str = ""


class ChatReply(BaseModel):
    """双通道回复协议：理性结构化 + 感性表达（D-007 分离）。"""

    rational: str
    emotional: str = ""
    pending_confirmations: list[str] = Field(default_factory=list)
    clarifications: list[str] = Field(default_factory=list)
    context_changes: list[str] = Field(default_factory=list)
    profile_changes: list[str] = Field(default_factory=list)


class ProfileExtractionItem(BaseModel):
    """从自然语言提取的一个用户画像候选（SDA-CONV-003）。"""

    kind: str = Field(
        description="explicit_preference | stable_tendency | current_state | ai_inference | unknown"
    )
    statement: str
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)


class ProfileExtractionResult(BaseModel):
    items: list[ProfileExtractionItem] = Field(default_factory=list)
