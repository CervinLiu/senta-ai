"""十类逻辑检查（SDA-VAL-001，1.0.16）：格式/类型/存在性/选项/范围/重复/矛盾/硬约束/证据/风险。

每个检查器只读不改：发现即报 issue，附带建议与可用选项。
检查器之间互不依赖，可单独使用（便于单测与按需组合）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from senta.validation.issues import (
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
)

# 风险等级序（用于范围判定）
RISK_ORDER = {"low": 0, "medium": 1, "high": 2, "critical": 3}

# 对象存在性解析器：(kind, identifier) -> bool
Resolver = Callable[[str, str], bool]


@dataclass
class CheckSpec:
    """检查规格（由 ValidationLayer 汇总后传给各检查器）。"""

    required_fields: tuple[str, ...] = ()
    field_types: dict[str, type | tuple[type, ...]] = field(default_factory=dict)
    allowed_options: dict[str, list[Any]] = field(default_factory=dict)
    ranges: dict[str, tuple[float | None, float | None]] = field(default_factory=dict)
    reference_fields: dict[str, str] = field(default_factory=dict)   # field -> 对象 kind
    resolver: Resolver | None = None
    hard_constraints: dict[str, Any] = field(default_factory=dict)    # 硬约束值
    evidence_fields: tuple[str, ...] = ()
    max_risk_level: str = "medium"
    contradiction_rules: tuple[tuple[str, str, str], ...] = ()  # (field_a, op, field_b)


# ---------- 1. 格式 ----------

def check_format(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for name in spec.required_fields:
        value = payload.get(name)
        if value is None or (isinstance(value, str) and not value.strip()):
            issues.append(ValidationIssue(
                code="validation.missing_field",
                check=CHECK_FORMAT,
                severity=SEVERITY_ERROR,
                field=name,
                message_key="correction.format",
                details={"expected": "非空值"},
                suggestion_key="correction.suggestion",
            ))
    return issues


# ---------- 2. 类型 ----------

def check_types(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for name, expected in spec.field_types.items():
        if name not in payload:
            continue
        value = payload[name]
        if value is None:
            continue
        expected_types = expected if isinstance(expected, tuple) else (expected,)
        # bool 是 int 的子类，数值校验时须排除
        ok = isinstance(value, expected_types)
        if expected_types == (int,) and isinstance(value, bool):
            ok = False
        if not ok:
            issues.append(ValidationIssue(
                code="validation.type_mismatch",
                check=CHECK_TYPE,
                severity=SEVERITY_ERROR,
                field=name,
                message_key="correction.type",
                message_params={"expected": "/".join(t.__name__ for t in expected_types)},
                details={"expected": [t.__name__ for t in expected_types],
                         "actual": type(value).__name__},
                suggestion_key="correction.suggestion",
            ))
    return issues


# ---------- 3. 存在性 ----------

def check_existence(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    if spec.resolver is None:
        return issues
    for name, kind in spec.reference_fields.items():
        value = payload.get(name)
        if value in (None, ""):
            continue
        try:
            exists = spec.resolver(kind, str(value))
        except Exception:
            exists = False
        if not exists:
            issues.append(ValidationIssue(
                code="validation.reference_missing",
                check=CHECK_EXISTENCE,
                severity=SEVERITY_ERROR,
                field=name,
                message_key="correction.existence",
                message_params={"kind": kind, "value": value},
                details={"kind": kind, "value": value},
                suggestion_key="correction.suggestion",
            ))
    return issues


# ---------- 4. 选项 ----------

def check_options(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for name, options in spec.allowed_options.items():
        if name not in payload:
            continue
        value = payload[name]
        if value in options:
            continue
        issues.append(ValidationIssue(
            code="validation.invalid_option",
            check=CHECK_OPTION,
            severity=SEVERITY_ERROR,
            field=name,
            message_key="correction.option",
            message_params={"value": value},
            details={"value": value},
            suggestion_key="correction.suggestion",
            available_options=list(options),
        ))
    return issues


# ---------- 5. 范围 ----------

def check_ranges(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for name, (low, high) in spec.ranges.items():
        if name not in payload:
            continue
        value = payload[name]
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            continue
        if (low is not None and value < low) or (high is not None and value > high):
            issues.append(ValidationIssue(
                code="validation.out_of_range",
                check=CHECK_RANGE,
                severity=SEVERITY_ERROR,
                field=name,
                message_key="correction.range",
                message_params={"value": value},
                details={"value": value, "min": low, "max": high},
                suggestion_key="correction.suggestion",
            ))
    return issues


# ---------- 6. 重复 ----------

def check_duplicates(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for name in spec.required_fields:
        value = payload.get(name)
        if not isinstance(value, list):
            continue
        seen: set = set()
        duplicates: list[Any] = []
        for item in value:
            key = repr(item)
            if key in seen:
                duplicates.append(item)
            else:
                seen.add(key)
        if duplicates:
            issues.append(ValidationIssue(
                code="validation.duplicate_item",
                check=CHECK_DUPLICATE,
                severity=SEVERITY_WARNING,
                field=name,
                message_key="correction.duplicate",
                details={"duplicates": duplicates},
                suggestion_key="correction.suggestion",
            ))
    return issues


# ---------- 7. 矛盾 ----------

def check_contradictions(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    """矛盾规则：(field_a, op, field_b)——op ∈ {"==", "!=", ">", "<", ">=", "<="}。

    例：("start_date", "<=", "end_date") 表示 start_date 必须早于等于 end_date；
    反例 payload 中 start > end 即为矛盾。
    """
    issues: list[ValidationIssue] = []
    for field_a, op, field_b in spec.contradiction_rules:
        left, right = payload.get(field_a), payload.get(field_b)
        if left is None or right is None:
            continue
        if not isinstance(left, (int, float, str)) or not isinstance(right, (int, float, str)):
            continue
        if isinstance(left, bool) or isinstance(right, bool):
            continue
        try:
            violated = {
                "==": left != right, "!=": left == right,
                ">": not left > right, "<": not left < right,
                ">=": not left >= right, "<=": not left <= right,
            }[op]
        except TypeError:
            continue
        if violated:
            issues.append(ValidationIssue(
                code="validation.contradictory_conditions",
                check=CHECK_CONTRADICTION,
                severity=SEVERITY_ERROR,
                field=f"{field_a}/{field_b}",
                message_key="correction.contradiction",
                message_params={"a": field_a, "b": field_b, "op": op},
                details={"left": left, "right": right, "op": op},
                suggestion_key="correction.suggestion",
            ))
    return issues


# ---------- 8. 硬约束 ----------

def check_hard_constraints(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for name, expected in spec.hard_constraints.items():
        if name not in payload:
            continue
        value = payload[name]
        if value != expected:
            issues.append(ValidationIssue(
                code="validation.hard_constraint_violated",
                check=CHECK_HARD_CONSTRAINT,
                severity=SEVERITY_ERROR,
                field=name,
                message_key="correction.hard_constraint",
                message_params={"expected": expected, "actual": value},
                details={"expected": expected, "actual": value},
                suggestion_key="correction.suggestion",
            ))
    return issues


# ---------- 9. 证据 ----------

def check_evidence(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    for name in spec.evidence_fields:
        value = payload.get(name)
        if value in (None, "", [], {}):
            issues.append(ValidationIssue(
                code="validation.evidence_missing",
                check=CHECK_EVIDENCE,
                severity=SEVERITY_WARNING,
                field=name,
                message_key="correction.evidence",
                details={"field": name},
                suggestion_key="correction.suggestion",
            ))
    return issues


# ---------- 10. 风险 ----------

def check_risk(payload: dict, spec: CheckSpec) -> list[ValidationIssue]:
    issues: list[ValidationIssue] = []
    level = payload.get("risk_level")
    if not isinstance(level, str):
        return issues
    ceiling = RISK_ORDER.get(spec.max_risk_level, 1)
    if RISK_ORDER.get(level, 0) > ceiling:
        issues.append(ValidationIssue(
            code="validation.risk_too_high",
            check=CHECK_RISK,
            severity=SEVERITY_ERROR,
            field="risk_level",
            message_key="correction.risk",
            message_params={"level": level, "max": spec.max_risk_level},
            details={"level": level, "max_level": spec.max_risk_level},
            suggestion_key="correction.suggestion",
        ))
    return issues
