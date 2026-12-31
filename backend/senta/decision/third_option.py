"""第三方案（SDA-DEC-004）：模板化生成，必须说明来源、代价、适用条件和失效条件。

模板限定为：组合 / 分阶段 / 试点后扩展 / 先补资料再决定。
"""

from __future__ import annotations

from senta.domain.context import DecisionContext, Option, Unknown
from senta.domain.decision_result import ScoreRow, ThirdOption, ThirdOptionKind


def _numeric_attributes(options: list[Option]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for option in options:
        values = {}
        for key, value in option.attributes.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                values[key] = float(value)
        out[option.option_id] = values
    return out


def _describe_merge(context: DecisionContext, a: Option, b: Option) -> str:
    attrs_a = _numeric_attributes([a])[a.option_id]
    attrs_b = _numeric_attributes([b])[b.option_id]
    shared = sorted(set(attrs_a) & set(attrs_b))
    only_a = sorted(set(attrs_a) - set(attrs_b))
    only_b = sorted(set(attrs_b) - set(attrs_a))
    parts = []
    if shared:
        parts.append("共同维度取较优值：" + "、".join(f"{k}" for k in shared))
    if only_a:
        parts.append(f"保留 {a.name} 独有维度：" + "、".join(only_a))
    if only_b:
        parts.append(f"保留 {b.name} 独有维度：" + "、".join(only_b))
    return "；".join(parts) if parts else "两方案属性互补"


def build_third_option(
    context: DecisionContext, rows: list[ScoreRow], strategy: str = "auto"
) -> ThirdOption | None:
    """基于前两名方案与 unknown 列表生成第三方案。"""
    alive = [r for r in rows if not r.eliminated]
    if len(alive) < 2:
        # 方案不足：只能补资料
        if not context.unknowns:
            return None
        return ThirdOption(
            kind=ThirdOptionKind.GATHER_INFO,
            name="先补资料再决定",
            description="当前候选方案不足或全部被淘汰，优先补齐关键未知信息后重新决策。",
            source_option_ids=[r.option_id for r in alive],
            cost="延迟决策时间",
            applicable_when="候选方案少于两个，或全部方案均被硬约束淘汰",
            fails_when="未知信息短期无法获取且决策不可延迟",
            resolves_conflict="方案池不足",
            provenance={"generated_by": "decision.third_option", "strategy": "gather_info", "is_model_generated": False},
        )

    by_id = {o.option_id: o for o in context.options}
    first, second = alive[0], alive[1]
    opt_a, opt_b = by_id[first.option_id], by_id[second.option_id]
    blocking = [u for u in context.unknowns if u.blocking]

    if blocking:
        kind = ThirdOptionKind.GATHER_INFO
        return ThirdOption(
            kind=kind,
            name="先补资料再决定",
            description="存在阻断性未知信息：" + "；".join(u.question for u in blocking)
            + "。建议先补齐后再做最终选择。",
            source_option_ids=[opt_a.option_id, opt_b.option_id],
            cost="决策延迟；可能需要额外资料成本",
            applicable_when="阻断性未知信息直接影响候选方案可行性时",
            fails_when="决策窗口不允许等待资料补齐",
            resolves_conflict="资料不足导致的分歧",
            provenance={"generated_by": "decision.third_option", "strategy": "gather_info", "is_model_generated": False},
        )

    if strategy == "combine" or strategy == "auto":
        return ThirdOption(
            kind=ThirdOptionKind.COMBINE,
            name=f"组合方案：{opt_a.name} + {opt_b.name}",
            description="将两个高分方案互补组合：" + _describe_merge(context, opt_a, opt_b),
            source_option_ids=[opt_a.option_id, opt_b.option_id],
            cost="通常高于单一方案（预算与工期取并集）",
            applicable_when="两方案在不同维度各有优势且互不冲突时",
            fails_when="组合后任一硬约束被破坏，或成本超出上限",
            resolves_conflict=f"{opt_a.name} 与 {opt_b.name} 的维度分歧",
            provenance={"generated_by": "decision.third_option", "strategy": "combine", "is_model_generated": False},
        )
    if strategy == "stage":
        return ThirdOption(
            kind=ThirdOptionKind.STAGE,
            name=f"分阶段方案：先 {opt_a.name}，后 {opt_b.name}",
            description=f"第一阶段执行 {opt_a.name}，验证关键假设后进入第二阶段 {opt_b.name}。",
            source_option_ids=[opt_a.option_id, opt_b.option_id],
            cost="总周期变长；两阶段之间可能有切换成本",
            applicable_when="后期方案依赖前期结果，且时间允许分段时",
            fails_when="阶段一结果无法验证阶段二假设，或总时间超限",
            resolves_conflict="速度与完整性的冲突",
            provenance={"generated_by": "decision.third_option", "strategy": "stage", "is_model_generated": False},
        )
    if strategy == "pilot":
        return ThirdOption(
            kind=ThirdOptionKind.PILOT,
            name=f"试点方案：小规模试行 {opt_a.name}",
            description=f"先以小范围试点验证 {opt_a.name} 的关键假设，再决定是否扩展到 {opt_b.name}。",
            source_option_ids=[opt_a.option_id, opt_b.option_id],
            cost="试点额外开销；全面推广时间后移",
            applicable_when="不确定性主要来自执行风险而非方向时",
            fails_when="试点范围无法代表真实场景，或试点成本接近全量",
            resolves_conflict="立即全面投入与观望之间的冲突",
            provenance={"generated_by": "decision.third_option", "strategy": "pilot", "is_model_generated": False},
        )
    # F16.1：三类补充策略并入主生成器，不再是"接口里有、产品里没有"
    if strategy == "scale_down":
        return ThirdOption(
            kind=ThirdOptionKind.SCALE_DOWN,
            name=f"缩小规模：{opt_a.name} 做个精简版",
            description=(
                f"把 {opt_a.name} 的目标缩小一档：只保留最关键的部分，其余延后。"
                "目的是用更小的代价先拿到主要收益，同时保留加码的空间。"
            ),
            source_option_ids=[opt_a.option_id],
            cost="收益上限降低；若日后要补全，可能需要二次投入",
            applicable_when="首选方案的成本或工期接近硬约束上限时",
            fails_when="精简版已经无法达成核心目标，做了也等于没做",
            resolves_conflict="想推进与怕投入过大之间的冲突",
            provenance={"generated_by": "decision.third_option", "strategy": "scale_down", "is_model_generated": False},
        )
    if strategy == "defer":
        return ThirdOption(
            kind=ThirdOptionKind.DEFER,
            name="延期：等条件成熟再动",
            description=(
                "现在不拍板，先把决策挂起，等外部条件（价格、政策、他人决定）明朗，"
                "或关键未知有答案后再回来。挂起期间要设复查时间点，避免无限拖延。"
            ),
            source_option_ids=[opt_a.option_id, opt_b.option_id],
            cost="时间成本；机会可能被别人拿走",
            applicable_when="外部条件短期会变化，且现在决定的代价明显偏高时",
            fails_when="存在不可推迟的硬约束窗口（报名截止、offer 有效期等）",
            resolves_conflict="现在就得定与信息还不够之间的冲突",
            provenance={"generated_by": "decision.third_option", "strategy": "defer", "is_model_generated": False},
        )
    if strategy == "do_nothing":
        return ThirdOption(
            kind=ThirdOptionKind.DO_NOTHING,
            name="暂不行动：维持现状",
            description=(
                "把「不改变」当成一个正经选项来评估：不投入、不承担新增风险，"
                "同时明确维持现状自身的时间成本与机会成本。"
            ),
            source_option_ids=[opt_a.option_id, opt_b.option_id],
            cost="维持现状的隐性成本（机会流失、问题延续）",
            applicable_when="所有方案都要付出不小代价而收益不确定时",
            fails_when="不行动的代价已经高于行动，或硬约束会因此被破坏",
            resolves_conflict="必须做点什么与其实可以不做之间的冲突",
            provenance={"generated_by": "decision.third_option", "strategy": "do_nothing", "is_model_generated": False},
        )
    return None
