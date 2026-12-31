"""纠偏验证层（SDA-VAL-001，1.0.16）：独立于决策引擎的逻辑校验 + 人工确认门。

定位：
- 决策引擎（senta/engine）管"怎么算"；本层管"输入合不合法、能不能算"；
- 两者分离：验证层不认识模型、不改数据、不做选择，只指出问题与可执行的改法。

铁律：
1. 不静默替换、不静默删除——只报告 + 建议 + 列可用选项；
2. 稳定错误码——下游可按 code 做门禁/统计；
3. 人工确认——有 error 级问题必须显式确认才允许继续（人工确认由调用方/UI 承载）。
"""

from __future__ import annotations

from typing import Any, Callable

from senta.validation.checks import (
    CheckSpec,
    Resolver,
    check_contradictions,
    check_duplicates,
    check_evidence,
    check_existence,
    check_format,
    check_hard_constraints,
    check_options,
    check_ranges,
    check_risk,
    check_types,
)
from senta.validation.issues import (
    ALL_CHECKS,
    SEVERITY_ERROR,
    SEVERITY_WARNING,
    ValidationIssue,
    ValidationReport,
)


class ValidationLayer:
    """逻辑纠偏验证层。

    spec 通过构造参数注入；check_spec 可按请求覆盖（多租户策略不同）。
    """

    def __init__(
        self,
        required_fields: tuple[str, ...] = (),
        field_types: dict[str, type | tuple[type, ...]] | None = None,
        allowed_options: dict[str, list[Any]] | None = None,
        ranges: dict[str, tuple[float | None, float | None]] | None = None,
        reference_fields: dict[str, str] | None = None,
        resolver: Resolver | None = None,
        hard_constraints: dict[str, Any] | None = None,
        evidence_fields: tuple[str, ...] = (),
        max_risk_level: str = "medium",
        contradiction_rules: tuple[tuple[str, str, str], ...] = (),
        audit: Callable[[str, dict], None] | None = None,
        checks: tuple[str, ...] = ALL_CHECKS,
    ) -> None:
        self.resolver = resolver
        self.audit = audit
        self.checks = tuple(checks)
        self.base_spec = CheckSpec(
            required_fields=tuple(required_fields),
            field_types=dict(field_types or {}),
            allowed_options=dict(allowed_options or {}),
            ranges=dict(ranges or {}),
            reference_fields=dict(reference_fields or {}),
            resolver=resolver,
            hard_constraints=dict(hard_constraints or {}),
            evidence_fields=tuple(evidence_fields),
            max_risk_level=max_risk_level,
            contradiction_rules=tuple(contradiction_rules),
        )

    # ---------- 主入口 ----------

    def validate(self, payload: dict, source: str = "user",
                 spec: CheckSpec | None = None) -> ValidationReport:
        """校验 payload，返回报告（不修改 payload）。"""
        spec = spec or self.base_spec
        data = payload if isinstance(payload, dict) else {"value": payload}
        issues: list[ValidationIssue] = []
        for name in self.checks:
            issues.extend(self._run_check(name, data, spec))

        report = ValidationReport(
            issues=issues,
            suggestions=self._suggestions(issues),
            corrected=False,
            requires_confirmation=any(i.severity == SEVERITY_ERROR for i in issues),
            source=source,
        )
        self._record(report)
        return report

    def confirm(self, report: ValidationReport, approved: bool,
                corrections: dict | None = None) -> dict:
        """人工确认门：批准则放行（可带显式修正），未批准则保持待确认。"""
        if approved:
            return {
                "status": "confirmed",
                "corrected": bool(corrections),
                "corrections": corrections or {},
                "issue_codes": report.error_codes,
            }
        return {
            "status": "pending_confirmation",
            "corrected": False,
            "corrections": {},
            "issue_codes": report.error_codes,
        }

    # ---------- 内部 ----------

    def _run_check(self, name: str, data: dict, spec: CheckSpec) -> list[ValidationIssue]:
        if name == "format":
            return check_format(data, spec)
        if name == "type":
            return check_types(data, spec)
        if name == "existence":
            return check_existence(data, spec)
        if name == "option":
            return check_options(data, spec)
        if name == "range":
            return check_ranges(data, spec)
        if name == "duplicate":
            return check_duplicates(data, spec)
        if name == "contradiction":
            return check_contradictions(data, spec)
        if name == "hard_constraint":
            return check_hard_constraints(data, spec)
        if name == "evidence":
            return check_evidence(data, spec)
        if name == "risk":
            return check_risk(data, spec)
        return []

    @staticmethod
    def _suggestions(issues: list[ValidationIssue]) -> list[str]:
        """把 issue 汇总为可执行建议（按 code 去重）。"""
        seen: set[str] = set()
        out: list[str] = []
        for issue in issues:
            if issue.code in seen:
                continue
            seen.add(issue.code)
            options = ("；可选：" + "、".join(str(o) for o in issue.available_options)
                       if issue.available_options else "")
            out.append(f"{issue.code}@{issue.field}{options}")
        return out

    def _record(self, report: ValidationReport) -> None:
        """写审计（验证层不写审计 = 问题会被静默吞掉）。"""
        if self.audit is None:
            return
        self.audit("validation.checked", {
            "source": report.source,
            "issue_count": len(report.issues),
            "error_codes": report.error_codes,
            "blocked": report.blocked,
            "requires_confirmation": report.requires_confirmation,
        })
