"""情景模拟（SDA-DEC-005）：改变变量 → 重算 → 说明推荐为何改变（或为何不变）。"""

from __future__ import annotations

from senta.decision.constraints import evaluate_hard_constraints, verification_by_option
from senta.decision.scoring import normalize_weights, recommendation_allowed, score_options
from senta.domain.context import Constraint, DecisionContext, Option
from senta.domain.decision_result import Scenario, ScoreRow

# 情景里的"成本 +30%"要落到真实属性上，否则只是文案变化。
_DIMENSION_ALIASES: dict[str, tuple[str, ...]] = {
    "cost": ("cost", "budget", "price", "fee", "expense"),
    "time": ("time", "weeks", "days", "duration"),
    "risk": ("risk",),
}
_RESERVED_KEYS = {"option_attributes", "constraints", "preferences"}


def _apply_relative_changes(options: list[Option], changes: dict) -> None:
    """把 ``{"cost": 0.3}`` 这类相对变化真正写进选项属性。

    支持维度名或其别名（budget/price、weeks/days）。0-1 区间的风险值加价后
    截断在区间内，避免算出 1.3 这种不存在的风险分。非数值变化直接忽略，
    由调用方保留原文，不悄悄当成已生效。
    """
    for dimension, delta in changes.items():
        if dimension in _RESERVED_KEYS:
            continue
        if isinstance(delta, bool) or not isinstance(delta, (int, float)):
            continue
        for option in options:
            attribute = next(
                (name for name in _DIMENSION_ALIASES.get(dimension, (dimension,))
                 if name in option.attributes),
                None,
            )
            if attribute is None:
                continue
            current = option.attributes[attribute]
            if isinstance(current, bool) or not isinstance(current, (int, float)):
                continue
            value = float(current) * (1.0 + float(delta))
            if dimension == "risk" and 0.0 <= float(current) <= 1.0:
                value = min(1.0, max(0.0, value))
            option.attributes[attribute] = round(value, 6)


def apply_changes(context: DecisionContext, changes: dict) -> tuple[list[Option], list[Constraint]]:
    """把变量变化应用到选项属性与约束上（深拷贝语义，不改原上下文）。

    changes 支持：
    - {"option_attributes": {option_id: {attr: value}}}：改选项属性
    - {"constraints": {constraint_id: {attr: value}}}：改约束（如放松预算上限）
    - {"preferences": {dimension: weight}}：改权重
    """
    options = [o.model_copy(deep=True) for o in context.options]
    constraints = [c.model_copy(deep=True) for c in context.constraints]

    for option_id, attrs in (changes.get("option_attributes") or {}).items():
        for option in options:
            if option.option_id == option_id:
                option.attributes.update(attrs)
    for constraint_id, updates in (changes.get("constraints") or {}).items():
        for constraint in constraints:
            if constraint.constraint_id == constraint_id:
                if "check" in updates and constraint.check:
                    constraint.check.update(updates["check"])
                if "kind" in updates:
                    constraint.kind = updates["kind"]
    _apply_relative_changes(options, changes)
    return options, constraints


def run_scenario(
    context: DecisionContext,
    scenario_id: str,
    name: str,
    changes: dict,
    weights_override: dict[str, float] | None = None,
    hard_action: str = "eliminate",
) -> Scenario:
    options, constraints = apply_changes(context, changes)
    weights = weights_override
    if changes.get("preferences"):
        weights = dict(normalize_weights(context.preferences))
        weights.update(changes["preferences"])
        total = sum(weights.values())
        if total > 0:
            weights = {k: v / total for k, v in weights.items()}

    survivors, violations = evaluate_hard_constraints(options, constraints, action=hard_action)
    rows, used_weights = score_options(survivors, context.preferences, constraints, weights_override=weights)

    eliminated_ids = {v["option_id"] for v in violations if v.get("action") == "eliminated"}
    all_rows: list[ScoreRow] = []
    for row in rows:
        all_rows.append(row)
    for option in context.options:
        if option.option_id in eliminated_ids and not any(r.option_id == option.option_id for r in all_rows):
            reason = next(
                (v for v in violations if v["option_id"] == option.option_id), {}
            )
            all_rows.append(
                ScoreRow(
                    option_id=option.option_id,
                    option_name=option.name,
                    total_score=0.0,
                    dimension_scores={},
                    eliminated=True,
                    elimination_reason="；".join(
                        x.get("reason", "") for x in reason.get("violations", [])
                    ) or "硬约束不满足",
                )
            )
    all_rows.sort(key=lambda r: (r.eliminated, -r.total_score))

    # 情景重算与主决策共用推荐门；变量变化不能绕过阻断性未知，也不能让
    # 空属性或未机检方案按稳定排序变成“推荐”。
    status = verification_by_option(options, constraints)
    pool = [r for r in all_rows if not r.eliminated and status.get(r.option_id) == "ok"]
    recommended = (
        pool[0].option_id
        if pool and recommendation_allowed(pool, context.unknowns)
        else None
    )
    return Scenario(
        scenario_id=scenario_id,
        decision_id=context.decision_id,
        name=name,
        changes=changes,
        score_rows=all_rows,
        recommended_option_id=recommended,
    )


def compare_with_baseline(baseline: Scenario, scenario: Scenario) -> tuple[bool, str]:
    """返回 (推荐是否变化, 解释)。"""
    if baseline.recommended_option_id == scenario.recommended_option_id:
        if scenario.recommended_option_id is None:
            return False, "两种条件下均未形成最终推荐：需先补齐阻断性未知或可比较数值依据。"
        top = next((r for r in scenario.score_rows if not r.eliminated), None)
        if top is None:
            return False, "两种条件下均无可行方案。"
        return False, (
            f"推荐未变（{top.option_name}）：变量变化未改变排序头部；"
            f"该方案在两种条件下的相对优势保持。"
        )
    if scenario.recommended_option_id is None:
        return True, "变化后未形成最终推荐：所有方案被淘汰，或仍缺阻断性未知/可比较数值依据。"
    new_top = next(r for r in scenario.score_rows if r.option_id == scenario.recommended_option_id)
    if baseline.recommended_option_id is None:
        return True, (
            f"从未形成最终推荐变为 {new_top.option_name}：变量变化后才具备可比较数值依据，"
            f"且无阻断性未知（新首选综合得分 {new_top.total_score}）。"
        )
    old_name = next(
        (r.option_name for r in baseline.score_rows if r.option_id == baseline.recommended_option_id),
        "原推荐",
    )
    return True, (
        f"推荐从 {old_name} 变为 {new_top.option_name}：变量变化改变了维度归一化结果或约束满足情况"
        f"（新首选综合得分 {new_top.total_score}）。"
    )
