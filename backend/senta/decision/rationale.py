"""F14.2 / F21.2 / F23.3 / F15.3：把"为什么"讲清楚的四件规则级工具。

设计原则
--------
* 全部是**确定性规则**，同一份上下文永远得到同一份解释，可复现、可审计；
* 只说"依据了什么、差在哪里"，不给"成功率 78%"这类伪造精度；
* 说话对象是用户，不是评审：措辞直接，不堆术语；
* 数据不足时**如实说不足**，不靠形容词撑场面。
"""

from __future__ import annotations

from senta.domain.context import DecisionContext
from senta.domain.decision_result import DecisionBranch, DecisionResult, ScoreRow

# 差距很小时不假装领先显著
_CLOSE_MARGIN = 0.05


def _row(rows: list[ScoreRow], option_id: str) -> ScoreRow | None:
    return next((r for r in rows if r.option_id == option_id), None)


def _ranked(rows: list[ScoreRow]) -> list[ScoreRow]:
    return sorted([r for r in rows if not r.eliminated], key=lambda r: -r.total_score)


def _fmt(value: float) -> str:
    return f"{round(float(value), 3)}"


# ─────────────────────────── F14.2 备选分别说理由 ───────────────────────────

def option_rationales(
    context: DecisionContext,
    rows: list[ScoreRow],
    recommended: str | None,
) -> dict[str, list[str]]:
    """给每个候选方案单独写理由，而不是只解释冠军。

    对每个方案说明三件事：它的分数由哪些维度支撑、它相对冠军差在哪、
    如果被硬约束淘汰则直接说明违反了哪一条。用户要能拿这份东西去说服别人。
    """
    names = {o.option_id: o.name for o in context.options}
    alive = _ranked(rows)
    winner = _row(rows, recommended) if recommended else (alive[0] if alive else None)
    out: dict[str, list[str]] = {}

    for row in rows:
        name = names.get(row.option_id, row.option_name or row.option_id)
        lines: list[str] = []
        if row.eliminated:
            lines.append(
                f"{name} 已出局：{row.elimination_reason or '不满足硬约束'}。"
                "出局不等于方案本身不好，而是当前约束下不可行。"
            )
            out[row.option_id] = lines
            continue

        scored = {d: s for d, s in row.dimension_scores.items() if s >= 0}
        missing = sorted(d for d, s in row.dimension_scores.items() if s < 0)
        if scored:
            best = sorted(scored.items(), key=lambda kv: kv[1], reverse=True)[:3]
            worst = sorted(scored.items(), key=lambda kv: kv[1])[:2]
            lines.append(
                f"{name} 综合 {_fmt(row.total_score)}，主要靠 "
                + "、".join(f"{d}({_fmt(s)})" for d, s in best) + " 支撑。"
            )
            if worst and worst[0][0] not in {d for d, _ in best}:
                lines.append(
                    f"它的相对短板是 " + "、".join(f"{d}({_fmt(s)})" for d, s in worst) + "。"
                )
        else:
            lines.append(f"{name} 缺少可比较的数值属性，无法给出分数。")

        if missing:
            lines.append(
                "以下维度没有数据：" + "、".join(missing)
                + "（按剩余权重归一，结论在这些维度上不成立）。"
            )

        if winner is not None and winner.option_id != row.option_id:
            gap = winner.total_score - row.total_score
            if gap <= 1e-9:
                lines.append(f"与 {names.get(winner.option_id, winner.option_id)} 分数并列，靠确定性决胜分出先后。")
            elif gap < _CLOSE_MARGIN:
                lines.append(
                    f"只比 {names.get(winner.option_id, winner.option_id)} 低 {_fmt(gap)}，"
                    "差距很小，换个侧重就可能反超。"
                )
            else:
                lines.append(
                    f"比 {names.get(winner.option_id, winner.option_id)} 低 {_fmt(gap)}，"
                    "在当前的权重与约束下不占优。"
                )
        elif winner is not None and winner.option_id == row.option_id:
            runner = next((r for r in alive if r.option_id != row.option_id), None)
            if runner is not None:
                lead = row.total_score - runner.total_score
                lines.append(
                    f"它是当前首选，领先第二名 {names.get(runner.option_id, runner.option_id)} "
                    f"{_fmt(lead)}。" + ("领先幅度很小，需要确认权重是否真实。" if lead < _CLOSE_MARGIN else "")
                )
        out[row.option_id] = lines
    return out


# ─────────────────────────── F21.2 少数意见何时更适合 ───────────────────────────

def minority_applicability(
    context: DecisionContext,
    rows: list[ScoreRow],
    minority: list[dict],
) -> list[dict]:
    """给每条少数意见补上"什么情况下它才是更合适的选择"。

    少数意见不是要被抹平的噪音：它往往代表另一种权重取舍。把适用条件写出来，
    用户才能在条件变化时知道该回头看哪一条，而不是重跑一遍全部推理。
    """
    names = {o.option_id: o.name for o in context.options}
    out: list[dict] = []
    for item in minority:
        option_id = str(item.get("option_id") or "")
        if not option_id:
            continue
        row = _row(rows, option_id)
        scored = ({d: s for d, s in row.dimension_scores.items() if s >= 0} if row else {})
        best = sorted(scored.items(), key=lambda kv: kv[1], reverse=True)[:2]
        dims = [d for d, _ in best]
        applicable = (
            f"当你更看重 {'、'.join(dims)} 时，这条意见更合适"
            if dims else
            "当现有权重与你真实在意的东西不一致时，这条意见更合适"
        )
        out.append({
            "perspective_id": item.get("perspective_id"),
            "option_id": option_id,
            "option_name": names.get(option_id, option_id),
            "applicable_when": applicable,
            "strength_dimensions": dims,
            "not_applicable_when": "当这些维度已被硬约束排除，或对应数据缺失时，不构成有效理由",
            "reasoning": item.get("reasoning", []),
            "note": "少数意见全文保留，仅补充适用条件，未做任何改写或降权。",
        })
    return out


# ─────────────────────────── F23.3 稳定性指标 ───────────────────────────

def stability(
    rows: list[ScoreRow],
    recommended: str | None,
    *,
    branches: list[DecisionBranch] | None = None,
    scenario_recommendations: list[str | None] | None = None,
) -> dict:
    """结论有多稳：分差余量 + 分支一致率 + 情景稳健性，三档定性。

    这是**规则启发式**，不是概率。它回答"结论容易被什么推翻"，
    不回答"有多大把握"。
    """
    alive = _ranked(rows)
    margin = None
    if len(alive) >= 2:
        margin = round(float(alive[0].total_score - alive[1].total_score), 6)

    branch_total = len(branches or [])
    branch_agree = 0
    branch_conflict: list[str] = []
    if branch_total:
        branch_agree = sum(1 for b in branches if b.recommended_option_id == recommended)
        branch_conflict = sorted({
            b.recommended_option_id for b in branches
            if b.recommended_option_id and b.recommended_option_id != recommended
        })

    scenario_total = len(scenario_recommendations or [])
    scenario_same = 0
    scenario_diff: list[str] = []
    for value in scenario_recommendations or []:
        if value == recommended:
            scenario_same += 1
        elif value:
            scenario_diff.append(value)

    signals: list[str] = []
    level = "unknown"
    if recommended is None:
        level = "not_applicable"
        signals.append("当前没有最终推荐（资料不足或存在阻断性未知），稳定性不适用。")
    else:
        if margin is None:
            signals.append("只有一个可行方案，名次没有比较意义。")
        elif margin < 1e-9:
            signals.append("与第二名完全并列，靠确定性规则决胜。")
        elif margin < _CLOSE_MARGIN:
            signals.append(f"与第二名只差 {margin}，权重稍有变化就可能换人。")
        else:
            signals.append(f"领先第二名 {margin}，在当前权重下有余量。")

        if branch_total:
            signals.append(f"{branch_agree}/{branch_total} 个自决分支同意该结论。")
            if branch_conflict:
                signals.append("不同分支另有首选：" + "、".join(branch_conflict) + "，已保留为分歧。")
        if scenario_total:
            signals.append(f"{scenario_same}/{scenario_total} 个情景下结论不变。")

        weak = (
            (margin is not None and margin < _CLOSE_MARGIN)
            or (branch_total and branch_agree / branch_total < 0.6)
            or (scenario_total and scenario_same / scenario_total < 0.6)
        )
        level = "low" if weak else "high"
        if weak and margin is not None and margin >= _CLOSE_MARGIN:
            level = "medium"

    return {
        "level": level,
        "margin_to_runner_up": margin,
        "branch_total": branch_total,
        "branch_agree": branch_agree,
        "branch_ratio": round(branch_agree / branch_total, 4) if branch_total else None,
        "branch_dissent_options": branch_conflict,
        "scenario_total": scenario_total,
        "scenario_same": scenario_same,
        "scenario_differ": sorted(set(scenario_diff)),
        "signals": signals,
        "is_probability": False,
        "meaning": "稳定性是规则启发式：说明结论容易被什么推翻，不代表成功概率。",
    }


# ─────────────────────────── F15.3 未知可能翻转 ───────────────────────────

def unknown_flips(context: DecisionContext, rows: list[ScoreRow], recommended: str | None) -> list[dict]:
    """把"哪个未知一旦有答案，结论会变"提前说清楚。

    用户明确写了 flip_condition 的直接采用；没写的，按"阻断性未知"和
    "该未知影响的方案"给出保守提示，不替用户编造翻转方向。
    """
    names = {o.option_id: o.name for o in context.options}
    alive = _ranked(rows)
    runner_up = alive[1].option_id if len(alive) > 1 else None
    out: list[dict] = []
    for unknown in context.unknowns:
        targets = [oid for oid in unknown.flip_to_option_ids if oid]
        if unknown.flip_condition:
            condition = unknown.flip_condition
        elif unknown.blocking:
            condition = "这条信息没拿到之前，任何最终推荐都不成立"
        else:
            condition = "拿到答案后需要重算，方向由答案决定，不预判"
        out.append({
            "unknown_id": unknown.unknown_id,
            "question": unknown.question,
            "impact": unknown.impact,
            "blocking": unknown.blocking,
            "flip_condition": condition,
            "could_flip_to": [{"option_id": oid, "option_name": names.get(oid, oid)} for oid in targets],
            "runner_up_if_flipped": (
                {"option_id": runner_up, "option_name": names.get(runner_up, runner_up)}
                if runner_up and not targets else None
            ),
            "note": "未知不等于坏消息；这里只说明它会改变什么，不预测它会是什么。",
        })
    return out
