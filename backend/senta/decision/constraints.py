"""硬约束检查与软约束处理（SDA-DEC-003）。

程序负责硬约束；模型不得直接修改或绕过（核心原则 3）。
"""

from __future__ import annotations

from typing import Any

from senta.domain.context import Constraint, Option

_OPS = {
    "<=": lambda a, b: a <= b,
    ">=": lambda a, b: a >= b,
    "<": lambda a, b: a < b,
    ">": lambda a, b: a > b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "in": lambda a, b: a in b,
    "not_in": lambda a, b: a not in b,
    "contains": lambda a, b: b in a,
}

# 页面/模型可能送来的等价写法。统一在入口归一，避免"用户填了等号却被当成
# 未知运算符"这种把有效输入判成无效的缺陷。
_OP_ALIASES = {"=": "==", "≤": "<=", "≥": ">=", "<>": "!=", "≠": "!=", "=<": "<=", "=>": ">="}
_NUMERIC_OPS = {"<", "<=", ">", ">=", "==", "!="}
_SCALARS = (str, int, float, bool)


class ConstraintViolation(Exception):
    pass


def normalize_op(op: Any) -> str:
    """归一比较符：``=``→``==``，全角 ≤/≥ 也可用。非法输入原样返回，由调用方报错。"""
    if not isinstance(op, str):
        return ""
    text = op.strip()
    return _OP_ALIASES.get(text, text)


def _as_number(value: Any) -> float | None:
    """可当数字比较就返回 float，否则 None。

    只对"看起来就是数"的字符串做转换（"100"、"100.0"、" 100 "），
    不把 "一百" 之类硬拗成数字——那样才会真正掩盖输入错误。
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            return None
    return None


def normalize_check(check: Any) -> tuple[dict | None, str]:
    """校验并归一 ``Constraint.check``。

    返回 ``(归一后的 check, 错误说明)``。没有 check 时返回 ``(None, "")``，
    表示"未提供机检规则"——这与"机检通过"是两件事，调用方必须区分。
    """
    if check is None:
        return None, ""
    if not isinstance(check, dict):
        return None, "check 必须是对象"
    attribute = check.get("attribute")
    if not isinstance(attribute, str) or not attribute.strip():
        return None, "check.attribute 必须是非空字符串"
    op = normalize_op(check.get("op", "=="))
    if op not in _OPS:
        return None, f"未知比较符 {check.get('op')!r}"
    if "value" not in check:
        return None, "check.value 缺失"
    value = check["value"]
    if not isinstance(value, _SCALARS):
        return None, "check.value 必须是字符串、数字或布尔值"
    return {"attribute": attribute.strip(), "op": op, "value": value}, ""


def check_constraint_detail(option: Option, constraint: Constraint) -> tuple[bool, str, str]:
    """返回 (是否满足, 原因, 失败类型)。

    失败类型：
    - ``ok``：已机检通过；
    - ``violation``：真实违规（有证据，可淘汰）；
    - ``missing_data``：选项缺属性，无法验证；
    - ``type_error``：值类型不兼容，无法验证；
    - ``unknown_op`` / ``invalid_check``：规则本身写错，无法验证；
    - ``not_checked``：硬限制没有机检规则，**不等于通过**。

    只有 ``ok`` 才算"已验证"。``missing_data`` / ``type_error`` /
    ``not_checked`` 一律是"未验证"，不得被当成通过，也不得被臆造为违规。
    """
    check, error = normalize_check(constraint.check)
    if error:
        return False, f"硬限制「{constraint.statement}」的机检规则无效：{error}", "invalid_check"
    if check is None:
        return False, f"硬限制「{constraint.statement}」没有机检规则，无法验证", "not_checked"
    attribute = check["attribute"]
    op = check["op"]
    expected = check["value"]
    if attribute not in option.attributes:
        # 资料不足：不能臆造满足，也不能臆造违规 → missing_data
        return False, f"选项缺少属性 {attribute}，无法验证约束「{constraint.statement}」", "missing_data"
    actual: Any = option.attributes[attribute]
    fn = _OPS.get(op)
    if fn is None:
        return False, f"未知比较符 {op}", "unknown_op"

    # 数值比较：属性与阈值都可解析为数字时按数值比，"100" 与 100 不再因为
    # 序列化差异变成"类型错误"（那会让超预算方案逃过淘汰）。
    if op in _NUMERIC_OPS:
        left, right = _as_number(actual), _as_number(expected)
        if left is not None and right is not None:
            ok = fn(left, right)
            if ok:
                return True, "", "ok"
            return False, f"{attribute}={actual!r} 不满足 {op} {expected!r}（{constraint.statement}）", "violation"

    try:
        ok = fn(actual, expected)
    except TypeError:
        return False, f"属性 {attribute} 类型不兼容：{actual!r} {op} {expected!r}", "type_error"
    if ok:
        return True, "", "ok"
    return False, f"{attribute}={actual!r} 不满足 {op} {expected!r}（{constraint.statement}）", "violation"


def check_constraint(option: Option, constraint: Constraint) -> tuple[bool, str]:
    """返回 (是否满足, 原因)。只有机检通过才是 True；缺规则/缺属性都是 False+原因。"""
    ok, reason, _ = check_constraint_detail(option, constraint)
    return ok, reason


def verification_by_option(
    options: list[Option], constraints: list[Constraint]
) -> dict[str, str]:
    """每个候选的硬限制验证状态：``ok`` / ``violation`` / ``unverified``。

    ``ok`` 才能进入正式推荐池；``violation`` 已被淘汰；``unverified``
    保留在结果里（供用户核对），但不能被当作"已可行"推荐。
    """
    hard = [c for c in constraints if str(c.kind) == "hard"]
    status: dict[str, str] = {}
    for option in options:
        state = "ok"
        for constraint in hard:
            ok, _reason, kind = check_constraint_detail(option, constraint)
            if ok:
                continue
            if kind == "violation":
                state = "violation"
                break
            if state != "violation":
                state = "unverified"
        status[option.option_id] = state
    return status


def verified_option_ids(options: list[Option], constraints: list[Constraint]) -> set[str]:
    """硬限制全部机检通过的候选。无硬限制时视为全部通过。"""
    status = verification_by_option(options, constraints)
    return {option_id for option_id, state in status.items() if state == "ok"}


def evaluate_hard_constraints(
    options: list[Option], constraints: list[Constraint], action: str = "eliminate"
) -> tuple[list[Option], list[dict]]:
    """返回 (存活选项, 违规记录)。

    action=eliminate：真实违规淘汰；action=flag：保留但标记（需用户确认）。
    注意：因资料缺失导致的"无法验证"一律标记（flagged）而非淘汰——
    缺失数据不等于违规，淘汰需要证据（核心原则：不得臆造）。
    """
    survivors: list[Option] = []
    violations: list[dict] = []
    for option in options:
        option_violations = []
        has_real_violation = False
        for constraint in constraints:
            if str(constraint.kind) != "hard":
                continue
            ok, reason, kind = check_constraint_detail(option, constraint)
            if not ok:
                option_violations.append(
                    {
                        "constraint_id": constraint.constraint_id,
                        "statement": constraint.statement,
                        "reason": reason,
                        "kind": kind,
                    }
                )
                if kind == "violation":
                    has_real_violation = True
        if option_violations and action == "eliminate" and has_real_violation:
            violations.append(
                {
                    "option_id": option.option_id,
                    "option_name": option.name,
                    "violations": option_violations,
                    "action": "eliminated",
                }
            )
        else:
            if option_violations:
                violations.append(
                    {
                        "option_id": option.option_id,
                        "option_name": option.name,
                        "violations": option_violations,
                        "action": "flagged",
                    }
                )
            survivors.append(option)
    return survivors, violations


def soft_constraint_penalties(options: list[Option], constraints: list[Constraint]) -> dict[str, float]:
    """软约束转为 0-1 惩罚系数（1=无惩罚）。用于评分前的调整。

    资料缺失导致的无法验证不施加惩罚（不得臆造）。
    """
    penalties: dict[str, float] = {}
    for option in options:
        penalty = 1.0
        for constraint in constraints:
            if str(constraint.kind) != "soft":
                continue
            ok, _, kind = check_constraint_detail(option, constraint)
            if not ok and kind != "missing_data":
                penalty *= 0.8
        penalties[option.option_id] = penalty
    return penalties
