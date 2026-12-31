"""纠偏问题模型（SDA-VAL-001，1.0.16）：稳定错误码 + 可执行建议。

不变量：
- code 稳定：跨版本只增不改（下游按 code 做门禁与统计）；
- issue 只报告不修改：验证层永不静默替换/删除字段内容（B5 硬约束）；
- 每条 issue 给出建议（suggestion_key）与可用选项（available_options），
  让人能直接改，而不是只被告知"有问题"。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# 检查类别（十类，对应用户验收口径）
CHECK_FORMAT = "format"
CHECK_TYPE = "type"
CHECK_EXISTENCE = "existence"
CHECK_OPTION = "option"
CHECK_RANGE = "range"
CHECK_DUPLICATE = "duplicate"
CHECK_CONTRADICTION = "contradiction"
CHECK_HARD_CONSTRAINT = "hard_constraint"
CHECK_EVIDENCE = "evidence"
CHECK_RISK = "risk"

ALL_CHECKS = (
    CHECK_FORMAT, CHECK_TYPE, CHECK_EXISTENCE, CHECK_OPTION, CHECK_RANGE,
    CHECK_DUPLICATE, CHECK_CONTRADICTION, CHECK_HARD_CONSTRAINT,
    CHECK_EVIDENCE, CHECK_RISK,
)

SEVERITY_ERROR = "error"
SEVERITY_WARNING = "warning"


@dataclass(frozen=True)
class ValidationIssue:
    """一条纠偏问题（不改数据，只指路）。"""

    code: str                       # 稳定错误码，如 validation.invalid_option
    check: str                      # 所属检查类别
    severity: str                   # error / warning
    field: str                      # 涉及字段（顶层字段名或路径）
    message_key: str = ""           # i18n 消息 key（correction.* ）
    message_params: dict[str, Any] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)
    suggestion_key: str = ""        # 纠偏建议的 i18n key
    available_options: list[Any] = field(default_factory=list)
    requires_confirmation: bool = True

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "check": self.check,
            "severity": self.severity,
            "field": self.field,
            "message_key": self.message_key,
            "message_params": self.message_params,
            "details": self.details,
            "suggestion_key": self.suggestion_key,
            "available_options": self.available_options,
            "requires_confirmation": self.requires_confirmation,
        }


@dataclass
class ValidationReport:
    """校验报告（问题 + 建议 + 是否需人工确认）。"""

    issues: list[ValidationIssue] = field(default_factory=list)
    suggestions: list[str] = field(default_factory=list)
    corrected: bool = False          # 恒为 False：验证层不改数据
    requires_confirmation: bool = False
    source: str = ""

    @property
    def blocked(self) -> bool:
        """存在 error 级问题即阻断（调用方据此拒绝进入计算）。"""
        return any(i.severity == SEVERITY_ERROR for i in self.issues)

    @property
    def error_codes(self) -> list[str]:
        return [i.code for i in self.issues if i.severity == SEVERITY_ERROR]

    def by_check(self, check: str) -> list[ValidationIssue]:
        return [i for i in self.issues if i.check == check]

    def to_dict(self) -> dict:
        return {
            "issues": [i.to_dict() for i in self.issues],
            "suggestions": self.suggestions,
            "corrected": self.corrected,
            "requires_confirmation": self.requires_confirmation,
            "blocked": self.blocked,
            "source": self.source,
        }
