"""用户画像：明确偏好、稳定倾向、当前状态、AI 推测、未知分层（SDA-CONV-003）。"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.domain.base import SdaEntity


class ProfileItemKind(str, Enum):
    EXPLICIT_PREFERENCE = "explicit_preference"
    STABLE_TENDENCY = "stable_tendency"
    CURRENT_STATE = "current_state"
    AI_INFERENCE = "ai_inference"
    UNKNOWN = "unknown"


class UserProfileItem(SdaEntity):
    item_id: str
    user_id: str
    kind: ProfileItemKind
    statement: str
    source: str = ""          # 来源（消息/证据/用户编辑）
    # confidence ∈ [0,1]：反映提取/记录可靠度，不代表用户陈述的明确程度
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    editable: bool = True
    # 用户是否确认过这条画像。未确认的推测不得进入后续判断。
    confirmed: bool = False
    deleted: bool = False     # 软删除，可恢复审计
    # 禁止未经授权营销使用：默认 False，置真必须走专用授权动作（见 ProfileService）
    marketing_use_allowed: bool = False
