"""SDA 逻辑纠偏验证层（SDA-VAL-001，1.0.16 Commercial-Ready Framework Baseline）。

十类检查：格式/类型/存在性/选项/范围/重复/矛盾/硬约束/证据/风险。
铁律：不静默替换删除、稳定错误码、列可用选项、写审计、需人工确认。
"""

from senta.validation.checks import RISK_ORDER, CheckSpec, Resolver
from senta.validation.issues import (
    ALL_CHECKS,
    CHECK_CONTRADICTION,
    CHECK_DUPLICATE,
    CHECK_EVIDENCE,
    CHECK_EXISTENCE,
    CHECK_FORMAT,
    CHECK_HARD_CONSTRAINT,
    CHECK_OPTION,
    CHECK_RANGE,
    CHECK_RISK,
    CHECK_TYPE,
    SEVERITY_ERROR,
    SEVERITY_WARNING,
    ValidationIssue,
    ValidationReport,
)
from senta.validation.layer import ValidationLayer

__all__ = [
    "ALL_CHECKS", "CHECK_CONTRADICTION", "CHECK_DUPLICATE", "CHECK_EVIDENCE",
    "CHECK_EXISTENCE", "CHECK_FORMAT", "CHECK_HARD_CONSTRAINT", "CHECK_OPTION",
    "CHECK_RANGE", "CHECK_RISK", "CHECK_TYPE", "CheckSpec", "RISK_ORDER",
    "Resolver", "SEVERITY_ERROR", "SEVERITY_WARNING", "ValidationIssue",
    "ValidationLayer", "ValidationReport",
]
