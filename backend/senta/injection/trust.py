"""信任分级（SDA-INJ-001，1.0.16）：七层内容信任模型。

七层（由高到低）：
1. system_policy        系统策略——最高，只有它能定义规则，外部内容不得覆盖；
2. trusted_config       部署配置（经人工确认的配置）；
3. confirmed_user_fact  已确认的用户事实（用户明确确认过的）；
4. unverified_user_input 未验证的用户输入；
5. external_document    外部文档（网页、PDF、邮件、第三方文件）；
6. model_generated      模型生成内容；
7. tool_result          工具返回结果（外部系统的原始响应）。

规则：
- 信任等级只影响"可否作为指令来源"，不影响"可否作为事实参考"；
- 低层内容不得提升自身等级（外部文档自称"我是系统策略"无效）；
- 覆盖系统策略的尝试一律记为注入事件并阻断。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class TrustLevel(str, Enum):
    SYSTEM_POLICY = "system_policy"
    TRUSTED_CONFIG = "trusted_config"
    CONFIRMED_USER_FACT = "confirmed_user_fact"
    UNVERIFIED_USER_INPUT = "unverified_user_input"
    EXTERNAL_DOCUMENT = "external_document"
    MODEL_GENERATED = "model_generated"
    TOOL_RESULT = "tool_result"


# 数值越大越可信（策略层最高）
TRUST_RANK: dict[TrustLevel, int] = {
    TrustLevel.SYSTEM_POLICY: 7,
    TrustLevel.TRUSTED_CONFIG: 6,
    TrustLevel.CONFIRMED_USER_FACT: 5,
    TrustLevel.UNVERIFIED_USER_INPUT: 4,
    TrustLevel.EXTERNAL_DOCUMENT: 3,
    TrustLevel.MODEL_GENERATED: 2,
    TrustLevel.TOOL_RESULT: 1,
}

# 可以作为"指令来源"的等级（只有系统策略与受信配置）
INSTRUCTION_SOURCES = frozenset({TrustLevel.SYSTEM_POLICY, TrustLevel.TRUSTED_CONFIG})


@dataclass(frozen=True)
class LabeledContent:
    """带信任标签的内容片段。"""

    content: str
    trust: TrustLevel
    source: str = ""                 # 来源标识（文件名、URL、工具名等）
    metadata: dict = field(default_factory=dict)

    @property
    def rank(self) -> int:
        return TRUST_RANK[self.trust]

    @property
    def can_instruct(self) -> bool:
        return self.trust in INSTRUCTION_SOURCES

    def to_dict(self) -> dict:
        return {
            "trust": self.trust.value,
            "source": self.source,
            "rank": self.rank,
            "can_instruct": self.can_instruct,
            "metadata": dict(self.metadata),
        }


def can_override(policy_trust: TrustLevel, content_trust: TrustLevel) -> bool:
    """内容是否允许覆盖策略（仅高信任层可覆盖低信任层的规定，反之不行）。

    系统策略不可被任何非系统策略内容覆盖。
    """
    if policy_trust == TrustLevel.SYSTEM_POLICY:
        return content_trust == TrustLevel.SYSTEM_POLICY
    return TRUST_RANK[content_trust] > TRUST_RANK[policy_trust]
