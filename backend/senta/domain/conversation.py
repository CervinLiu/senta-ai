"""会话与消息。消息区分理性/感性双通道；原文永不因摘要删除。"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.domain.base import SdaEntity


class MessageRole(str, Enum):
    USER = "user"
    ASSISTANT = "assistant"
    SYSTEM = "system"
    TOOL = "tool"


class ResponseChannel(str, Enum):
    """感性层与理性层分离（D-007）：情绪理解不改写事实。"""

    RATIONAL = "rational"
    EMOTIONAL = "emotional"
    SYSTEM = "system"


class Conversation(SdaEntity):
    conversation_id: str
    project_id: str
    title: str = ""
    status: str = "active"
    # 折叠（压缩）后的会话可展开：保留被折叠消息的 internal_id 列表
    folded_message_ids: list[str] = Field(default_factory=list)
    summary_ref: str | None = None


class Message(SdaEntity):
    message_id: str
    conversation_id: str
    project_id: str
    role: MessageRole
    channel: ResponseChannel = ResponseChannel.RATIONAL
    content: str
    # 原文引用（对象存储键）；摘要存在时原文也不删（核心原则 5）
    raw_ref: str | None = None
    attachments: list[str] = Field(default_factory=list)  # evidence internal_ids
    # 该消息触发的上下文变更（结构化目标/偏好/约束等 internal_id）
    context_changes: list[str] = Field(default_factory=list)
    trace_id: str | None = None
    # 澄清问题与确认门状态
    pending_clarifications: list[str] = Field(default_factory=list)
    confirmation_required: bool = False
    confirmation_state: str | None = None  # pending | confirmed | rejected
