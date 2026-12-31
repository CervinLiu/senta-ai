"""F24.1 第三方案遗漏审查 + F24.3 发现错误回环修正。

为什么要单独一个模块
--------------------
审议最容易犯的错不是算错分，而是**根本没把选项想全**：用户给了 A 和 B，
系统就在 A 和 B 之间选，没人问"是不是还有第三种走法"。

审查不是"要求七种都想一遍"——那只会制造噪音。审查的是**选得对不对**：

* 存在阻断性未知，却给了一个"组合方案"→ 这是真的漏了「先补资料」；
* 首选方案成本/工期已经贴着硬约束上限，却只给了"分阶段"→ 该给「缩小规模」；
* 两个方案互斥且都不可推迟，却给了"延期"→ 这个第三方案本身不成立；
* 只有一个可行方案 → 该补的可能是"暂不行动"或"先补资料"。

边界：只做结构审查，不评价方案好坏；不自动生成用户没提过的事实；
自动回环只在**原本没有第三方案**时执行，已有第三方案时只记录审查结论，
绝不偷偷替换用户已经看到的结论。
"""

from __future__ import annotations

from senta.domain.context import DecisionContext
from senta.domain.decision_result import ScoreRow, ThirdOption, ThirdOptionKind

KIND_LABELS: dict[str, str] = {
    ThirdOptionKind.COMBINE.value: "组合：把两个方案的互补部分拼起来",
    ThirdOptionKind.STAGE.value: "分阶段：先做一个，验证后再做另一个",
    ThirdOptionKind.PILOT.value: "试点：小范围先试，再决定是否铺开",
    ThirdOptionKind.GATHER_INFO.value: "先补资料：关键信息没拿到前不急着定",
    ThirdOptionKind.SCALE_DOWN.value: "缩小规模：把方案做小一档，降低一次性投入",
    ThirdOptionKind.DEFER.value: "延期：等条件成熟再动",
    ThirdOptionKind.DO_NOTHING.value: "暂不行动：把「不改变」当成一个正经选项",
}


def _numeric(option) -> dict[str, float]:
    return {
        k: float(v) for k, v in option.attributes.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }


def _caps(context: DecisionContext) -> dict[str, float]:
    caps: dict[str, float] = {}
    for constraint in context.constraints:
        check = constraint.check or {}
        if (isinstance(check, dict) and check.get("op") in ("<=", "<")
                and isinstance(check.get("value"), (int, float))):
            caps[str(check.get("attribute"))] = float(check["value"])
    return caps


def _near_cap(context: DecisionContext, rows: list[ScoreRow]) -> list[str]:
    caps = _caps(context)
    by_id = {o.option_id: o for o in context.options}
    hits: list[str] = []
    for row in rows:
        if row.eliminated:
            continue
        numeric = _numeric(by_id[row.option_id]) if row.option_id in by_id else {}
        for attr, cap in caps.items():
            value = numeric.get(attr)
            if value is not None and cap > 0 and value >= 0.8 * cap:
                hits.append(f"{row.option_name} 的 {attr}={value:g} 已接近上限 {cap:g}")
    return hits


def review_third_option(
    context: DecisionContext,
    rows: list[ScoreRow],
    third: ThirdOption | None,
) -> dict:
    """审查当前第三方案是否与处境匹配，并给出是否需要回环的判断。"""
    alive = [r for r in rows if not r.eliminated]
    blocking = [u for u in context.unknowns if u.blocking]
    near_cap = _near_cap(context, rows)
    current_kind = str(getattr(getattr(third, "kind", None), "value", getattr(third, "kind", "")) or "")
    covered = [current_kind] if current_kind else []

    findings: list[dict] = []
    target: str | None = None
    if third is None and len(alive) >= 2:
        findings.append({
            "kind": "no_third_option", "severity": "high", "suggest": ThirdOptionKind.GATHER_INFO.value,
            "detail": "有两个以上可行方案，但完全没有给出第三种走法，用户被迫二选一。",
        })
        target = ThirdOptionKind.GATHER_INFO.value if blocking else ThirdOptionKind.STAGE.value
    if blocking and current_kind and current_kind != ThirdOptionKind.GATHER_INFO.value:
        findings.append({
            "kind": "blocking_unknown_not_gathered", "severity": "high",
            "suggest": ThirdOptionKind.GATHER_INFO.value,
            "detail": f"有 {len(blocking)} 个阻断性未知，第三方案却是「{KIND_LABELS.get(current_kind, current_kind)}」，"
                      "顺序错了：应先补资料再谈组合/分阶段。",
        })
        target = target or ThirdOptionKind.GATHER_INFO.value
    if near_cap and current_kind and current_kind not in (
        ThirdOptionKind.SCALE_DOWN.value, ThirdOptionKind.STAGE.value, ThirdOptionKind.PILOT.value,
    ):
        findings.append({
            "kind": "over_budget_alternative_missing", "severity": "medium",
            "suggest": ThirdOptionKind.SCALE_DOWN.value,
            "detail": "首选已接近硬约束上限（" + "；".join(near_cap[:2]) + "），第三方案没有给出更小一档的做法。",
        })
        target = target or ThirdOptionKind.SCALE_DOWN.value
    if current_kind == ThirdOptionKind.DEFER.value and [c for c in context.constraints
                                                       if str(getattr(c.kind, "value", c.kind)) == "hard"]:
        findings.append({
            "kind": "defer_against_hard_deadline", "severity": "medium",
            "suggest": ThirdOptionKind.SCALE_DOWN.value,
            "detail": "存在硬约束（可能有截止窗口），「延期」这条路径本身可能不成立，需要先确认期限。",
        })
        target = target or ThirdOptionKind.SCALE_DOWN.value

    high = [f for f in findings if f["severity"] == "high"]
    return {
        "covered_kinds": covered,
        "findings": findings,
        "high_severity_count": len(high),
        "verdict": "gap" if findings else "ok",
        "needs_revision": bool(target),
        "revision_target": target,
        "considered_alternatives": [k for k in KIND_LABELS if k not in covered],
        "summary": (
            "第三方案审查通过：给出的第三方案与当前处境匹配。"
            if not findings else
            "；".join(f["detail"] for f in findings[:2])
        ),
        "note": "审查只看结构是否匹配处境，不评价方案优劣；建议的候选仍需用户确认。",
    }


def stages_for_revision(target: str) -> str:
    """回环要回到决策链的哪一段。"""
    return {
        ThirdOptionKind.COMBINE.value: "compare",
        ThirdOptionKind.STAGE.value: "compare",
        ThirdOptionKind.PILOT.value: "compare",
        ThirdOptionKind.GATHER_INFO.value: "build_context",
        ThirdOptionKind.SCALE_DOWN.value: "compare",
        ThirdOptionKind.DEFER.value: "compare",
        ThirdOptionKind.DO_NOTHING.value: "compare",
    }.get(target, "compare")
