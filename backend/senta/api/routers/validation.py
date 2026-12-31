"""逻辑纠偏验证 API（SDA-VAL-001，1.0.16）。

- POST /validation/validate：对任意结构化载荷跑十类检查，返回问题 + 建议 +
  可用选项 + 是否需人工确认（永不改写调用方数据）；
- 校验规格随请求传入（required_fields / types / options / ranges / 约束等），
  便于同一服务承载不同业务的纠偏规则。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import ok
from senta.core.errors import ValidationError
from senta.validation import CheckSpec, ValidationLayer

router = APIRouter()


def _spec_from_body(body: dict, resolver=None) -> CheckSpec:
    """从请求体构造检查规格（未提供的检查项不启用）。"""
    ranges: dict[str, tuple[float | None, float | None]] = {}
    for name, bound in (body.get("ranges") or {}).items():
        if isinstance(bound, (list, tuple)) and len(bound) == 2:
            ranges[name] = (bound[0], bound[1])
    types: dict[str, type | tuple[type, ...]] = {}
    for name, type_name in (body.get("types") or {}).items():
        resolved = {
            "str": str, "int": int, "float": float, "bool": bool,
            "list": list, "dict": dict,
        }.get(str(type_name))
        if resolved is not None:
            types[name] = resolved
    rules = tuple(
        (r[0], r[1], r[2]) for r in (body.get("contradiction_rules") or [])
        if isinstance(r, (list, tuple)) and len(r) == 3
    )
    return CheckSpec(
        required_fields=tuple(body.get("required_fields") or ()),
        field_types=types,
        allowed_options={k: list(v) for k, v in (body.get("options") or {}).items()},
        ranges=ranges,
        reference_fields=dict(body.get("references") or {}),
        resolver=resolver,
        hard_constraints=dict(body.get("hard_constraints") or {}),
        evidence_fields=tuple(body.get("evidence_fields") or ()),
        max_risk_level=str(body.get("max_risk_level", "medium")),
        contradiction_rules=rules,
    )


@router.post("/validation/validate")
def validate_payload(request: Request, body: dict):
    """跑逻辑纠偏验证：返回问题清单与建议，不修改载荷。"""
    payload = body.get("payload")
    if not isinstance(payload, dict):
        raise ValidationError("payload 必须是对象")
    layer = ValidationLayer()
    spec = _spec_from_body(body)
    report = layer.validate(payload, source=str(body.get("source", "user")), spec=spec)
    data = report.to_dict()
    # 补上 i18n 消息（按请求语言渲染，code 稳定不变）
    from senta.i18n import t

    locale = getattr(request.state, "locale", "zh-CN")
    for issue in data["issues"]:
        if issue.get("message_key"):
            issue["message"] = t(issue["message_key"], locale, **issue.get("message_params") or {})
        if issue.get("suggestion_key"):
            suggestion = t(issue["suggestion_key"], locale)
            if issue.get("available_options"):
                suggestion = f"{suggestion}（可选：{'、'.join(str(o) for o in issue['available_options'])}）"
            issue["suggestion"] = suggestion
    return ok(data, request)


@router.post("/validation/confirm")
def confirm_validation(request: Request, body: dict):
    """人工确认门：approved=true 才放行（可带显式修正，不做静默替换）。"""
    approved = bool(body.get("approved", False))
    corrections = body.get("corrections") or {}
    issue_codes = list(body.get("issue_codes") or [])
    if approved:
        return ok({
            "status": "confirmed",
            "corrected": bool(corrections),
            "corrections": corrections,
            "issue_codes": issue_codes,
        }, request)
    return ok({
        "status": "pending_confirmation",
        "corrected": False,
        "corrections": {},
        "issue_codes": issue_codes,
    }, request)
