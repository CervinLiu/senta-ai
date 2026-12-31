"""SDA 抗提示注入（SDA-INJ-001，1.0.16 Commercial-Ready Framework Baseline）。

七层信任分级 + 注入检测 + 处置策略：外部文档/模型输出/工具结果中的指令一律当数据，
不得覆盖系统策略。
"""

from senta.injection.detector import InjectionDetector, InjectionFinding
from senta.injection.policy import InjectionPolicy, InjectionVerdict
from senta.injection.trust import (
    INSTRUCTION_SOURCES,
    TRUST_RANK,
    LabeledContent,
    TrustLevel,
    can_override,
)

__all__ = [
    "INSTRUCTION_SOURCES", "InjectionDetector", "InjectionFinding", "InjectionPolicy",
    "InjectionVerdict", "LabeledContent", "TRUST_RANK", "TrustLevel", "can_override",
]
