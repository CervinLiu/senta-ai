"""多次自决（SDA-DEC-006）：结构化分支 + 反方审查 + 分歧分析 + 综合。

分支策略：baseline / weight_variant / adversarial / risk_first / cost_first / insufficient_info。
不是"多想几次"，而是保存可审计的结构化分支。
"""

from __future__ import annotations

from senta.core.hashing import stable_hash
from senta.decision.constraints import evaluate_hard_constraints, verification_by_option
from senta.decision.scoring import normalize_weights, recommendation_allowed, score_options
from senta.domain.context import Constraint, DecisionContext, Preference
from senta.domain.decision_result import BranchStrategy, DecisionBranch, ScoreRow

# 预置权重变体：同一组偏好，不同侧重
_WEIGHT_VARIANTS: dict[str, dict[str, float]] = {
    "value_heavy": {"value": 0.5, "cost": 0.2, "risk": 0.1, "feasibility": 0.1, "time": 0.1},
    "cost_heavy": {"value": 0.15, "cost": 0.5, "risk": 0.15, "feasibility": 0.1, "time": 0.1},
    "risk_heavy": {"value": 0.2, "cost": 0.15, "risk": 0.45, "feasibility": 0.1, "time": 0.1},
}


def _branch_weights(context: DecisionContext, strategy: BranchStrategy) -> dict[str, float]:
    base = normalize_weights(context.preferences)
    if strategy == BranchStrategy.WEIGHT_VARIANT:
        variant = _WEIGHT_VARIANTS["value_heavy"]
        dims = set(base) | set(variant)
        return {d: variant.get(d, 0.0) for d in dims}
    if strategy == BranchStrategy.RISK_FIRST:
        return {d: (0.6 if d == "risk" else 0.4 / max(1, len(base) - 1)) for d in base}
    if strategy == BranchStrategy.COST_FIRST:
        return {d: (0.6 if d == "cost" else 0.4 / max(1, len(base) - 1)) for d in base}
    return base


def run_branch(
    context: DecisionContext,
    branch_id: str,
    strategy: BranchStrategy,
    hard_action: str = "eliminate",
    weights_override: dict[str, float] | None = None,
) -> DecisionBranch:
    if not isinstance(strategy, BranchStrategy):
        strategy = BranchStrategy(str(strategy))
    weights = weights_override if weights_override is not None else _branch_weights(context, strategy)
    survivors, violations = evaluate_hard_constraints(context.options, context.constraints, action=hard_action)
    rows, used = score_options(survivors, context.preferences, context.constraints, weights_override=weights)

    eliminated_ids = {v["option_id"] for v in violations if v.get("action") == "eliminated"}
    for option in context.options:
        if option.option_id in eliminated_ids and not any(r.option_id == option.option_id for r in rows):
            reason = next((v for v in violations if v["option_id"] == option.option_id), {})
            rows.append(
                ScoreRow(
                    option_id=option.option_id,
                    option_name=option.name,
                    total_score=0.0,
                    dimension_scores={},
                    eliminated=True,
                    elimination_reason="；".join(x.get("reason", "") for x in reason.get("violations", []))
                    or "硬约束不满足",
                )
            )
    rows.sort(key=lambda r: (r.eliminated, -r.total_score))

    # 排序只用于展示：与主评估相同，资料不足或存在阻断性未知时不得把首行
    # 伪装为分支推荐，更不能由分支投票反向制造推荐。硬限制未机检通过的
    # 候选同样不进入分支推荐池。
    status = verification_by_option(context.options, context.constraints)
    pool = [r for r in rows if not r.eliminated and status.get(r.option_id) == "ok"]
    recommended = (
        pool[0].option_id
        if pool and recommendation_allowed(pool, context.unknowns)
        else None
    )
    reasoning = f"策略 {strategy.value}；权重 {used}"
    findings: list[str] = []

    if strategy == BranchStrategy.ADVERSARIAL:
        # 反方审查：针对当前首选，列出攻击点
        if recommended:
            top = next(r for r in rows if r.option_id == recommended)
            weak_dims = [
                d for d, s in top.dimension_scores.items() if s >= 0 and s < 0.35
            ]
            missing_dims = [d for d, s in top.dimension_scores.items() if s < 0]
            if weak_dims:
                findings.append(f"反方指出：{top.option_name} 在维度 {weak_dims} 得分偏低。")
            if missing_dims:
                findings.append(f"反方指出：{top.option_name} 缺少 {missing_dims} 数据，结论可信度受限。")
            runner_up = next((r for r in rows if not r.eliminated and r.option_id != recommended), None)
            if runner_up and top.total_score - runner_up.total_score < 0.05:
                findings.append(
                    f"反方指出：与 {runner_up.option_name} 分差仅 "
                    f"{round(top.total_score - runner_up.total_score, 4)}，领先不显著。"
                )
            if not findings:
                findings.append("反方审查未发现显著弱点。")
    elif strategy == BranchStrategy.INSUFFICIENT_INFO:
        missing = [
            f"{o.name}: {[d for d, s in _score_map(rows, o.option_id).items() if s < 0]}"
            for o in context.options
            if any(s < 0 for s in _score_map(rows, o.option_id).values())
        ]
        if missing:
            findings.append("资料不足维度：" + "；".join(missing) + "。结论在这些维度上不成立。")
        else:
            findings.append("关键维度数据完整。")

    return DecisionBranch(
        branch_id=branch_id,
        decision_id=context.decision_id,
        strategy=strategy,
        weights=used,
        score_rows=rows,
        recommended_option_id=recommended,
        reasoning=reasoning,
        adversarial_findings=findings,
    )


def _score_map(rows: list[ScoreRow], option_id: str) -> dict[str, float]:
    row = next((r for r in rows if r.option_id == option_id), None)
    return row.dimension_scores if row else {}


def run_self_decide(
    context: DecisionContext,
    strategies: list[BranchStrategy] | None = None,
    hard_action: str = "eliminate",
) -> list[DecisionBranch]:
    strategies = strategies or [
        BranchStrategy.BASELINE,
        BranchStrategy.WEIGHT_VARIANT,
        BranchStrategy.ADVERSARIAL,
        BranchStrategy.RISK_FIRST,
        BranchStrategy.COST_FIRST,
        BranchStrategy.INSUFFICIENT_INFO,
    ]
    branches = []
    for index, strategy in enumerate(strategies):
        if not isinstance(strategy, BranchStrategy):
            strategy = BranchStrategy(str(strategy))
        branch_id = f"{context.decision_id}-B{index + 1:02d}"
        branches.append(run_branch(context, branch_id, strategy, hard_action=hard_action))
    return branches


def synthesize(branches: list[DecisionBranch]) -> tuple[str | None, list[str], list[str]]:
    """综合分支：多数推荐 + 分歧说明。返回 (综合推荐, 理由, 分歧列表)。"""
    votes: dict[str, int] = {}
    for branch in branches:
        if branch.recommended_option_id:
            votes[branch.recommended_option_id] = votes.get(branch.recommended_option_id, 0) + 1
    if not votes:
        return None, ["所有分支均未形成最终推荐（无可行方案、阻断性未知或缺少可比较数值依据）。"], []

    ranked = sorted(votes.items(), key=lambda kv: (-kv[1], kv[0]))
    top_option, top_votes = ranked[0]
    name = next(
        (r.option_name for b in branches for r in b.score_rows if r.option_id == top_option), top_option
    )
    reasons = [f"{top_votes}/{len(branches)} 个分支推荐 {name}（{top_option}）。"]

    divergences: list[str] = []
    if len(ranked) > 1:
        other, other_votes = ranked[1]
        other_name = next(
            (r.option_name for b in branches for r in b.score_rows if r.option_id == other), other
        )
        divergences.append(
            f"分支分歧：{other_votes}/{len(branches)} 个分支推荐 {other_name}（{other}）；"
            "分歧主要来自权重侧重不同，已如实呈现而非静默选择。"
        )
    for branch in branches:
        if branch.strategy == BranchStrategy.ADVERSARIAL and branch.adversarial_findings:
            divergences.extend(branch.adversarial_findings)
    if not divergences:
        divergences.append("各分支结论一致。")
    return top_option, reasons, divergences
