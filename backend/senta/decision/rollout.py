"""F17.2 选后全链条推演 + F17.3 正常/乐观/困难三情景。

诚实边界
--------
推演是**结构化模板 + 规则推演**，不是预言。它输出"接下来会发生哪几步、每步靠什么、
哪一步最可能先崩、什么条件下该停手"，但不承诺这些阶段一定按顺序发生，
也不给"成功率"。三情景的数值偏移是**假设**，标明是假设，不改用户原始数据。
"""

from __future__ import annotations

from senta.decision.scenarios import compare_with_baseline, run_scenario
from senta.domain.context import DecisionContext
from senta.domain.decision_result import Scenario, ScoreRow

# 三情景的假设偏移（成本/工期/风险），全部标注为假设而非观测
SCENARIO_ASSUMPTIONS: tuple[dict, ...] = (
    {"kind": "normal", "name": "正常情景", "changes": {},
     "fallback": "维持当前推荐", "stop_if": "关键假设被证伪"},
    {"kind": "optimistic", "name": "乐观情景",
     "changes": {"cost": -0.15, "time": -0.15},
     "fallback": "可提前扩展或加码", "stop_if": "乐观前提缺乏证据支持"},
    {"kind": "adverse", "name": "困难情景",
     "changes": {"cost": 0.30, "time": 0.30, "risk": 0.30},
     "fallback": "缩小规模 / 延期 / 暂不行动", "stop_if": "硬约束不满足或资料不足"},
)


def _stage_template(option_name: str, numeric_dims: dict[str, float]) -> list[dict]:
    """四阶段骨架；带数量级时把"预算/工期"说成可检查的门槛。"""
    budget = numeric_dims.get("cost") or numeric_dims.get("budget")
    duration = numeric_dims.get("time") or numeric_dims.get("duration_weeks")
    gates = []
    if budget:
        gates.append(f"花费不超过 {budget:g} 的 50%")
    if duration:
        gates.append(f"用掉不超过 {duration:g} 的时间的一半")
    gate_text = "；".join(gates) if gates else "阶段内的关键指标可测且未被突破"
    return [
        {"stage": 1, "name": "准备与前置条件", "depends_on": [],
         "done_when": "资料、授权、预算额度都到位",
         "failure_point": "前置资料或授权没拿到，后面全是空转"},
        {"stage": 2, "name": "小范围执行", "depends_on": [1],
         "done_when": gate_text,
         "failure_point": "关键假设不成立（最常见的是成本或时间被低估）"},
        {"stage": 3, "name": "评估与纠偏", "depends_on": [2],
         "done_when": "有可对比的实际数据，能判断要不要继续",
         "failure_point": "指标不可测，只能靠感觉判断"},
        {"stage": 4, "name": "扩展或收尾", "depends_on": [3],
         "done_when": "达到预期目标，或已按停止条件退出",
         "failure_point": "成本超上限，或外部条件已经变了"},
    ]


def rollout_stages(
    context: DecisionContext,
    rows: list[ScoreRow],
    recommended: str | None,
) -> dict:
    """F17.2：把"选了之后会怎样"拆成可检查的阶段，而不是一句"照做就行"。"""
    row = next((r for r in rows if r.option_id == recommended), None) if recommended else None
    option = next((o for o in context.options if o.option_id == recommended), None) if recommended else None
    name = option.name if option else (row.option_name if row else "（当前无确定方案）")
    numeric = {
        k: float(v) for k, v in (option.attributes if option else {}).items()
        if isinstance(v, (int, float)) and not isinstance(v, bool)
    }
    stages = _stage_template(name, numeric)
    stop_conditions = [c.statement for c in context.constraints if str(getattr(c.kind, "value", c.kind)) == "hard"]
    stop_conditions += [f"未知项未被回答：{u.question}" for u in context.unknowns if u.blocking]
    stop_conditions.append("预算或时间超过预定上限")
    return {
        "option_id": recommended,
        "option_name": name,
        "stages": stages,
        "stop_conditions": stop_conditions,
        "assumptions_marked": True,
        "not_a_forecast": True,
        "note": (
            "推演是阶段模板：说明每步靠什么、哪步最容易先崩、什么条件下停手。"
            "它不预测未来，也不承诺阶段一定按顺序发生。"
        ),
    }


def three_scenarios(
    context: DecisionContext,
    hard_action: str = "eliminate",
) -> list[Scenario]:
    """F17.3：正常/乐观/困难三情景，各带失败备选与停止条件。"""
    baseline = run_scenario(context, f"{context.decision_id}-S-normal", "基线（无变化）", {},
                            hard_action=hard_action)
    out: list[Scenario] = []
    for index, spec in enumerate(SCENARIO_ASSUMPTIONS, start=1):
        scenario = run_scenario(
            context, f"{context.decision_id}-S{index}", spec["name"], dict(spec["changes"]),
            hard_action=hard_action,
        )
        changed, explanation = compare_with_baseline(baseline, scenario)
        scenario.changed = changed
        scenario.delta_explanation = explanation
        scenario.kind = spec["kind"]
        scenario.fallback = spec["fallback"]
        scenario.stop_if = spec["stop_if"]
        out.append(scenario)
    return out


def scenario_summary(scenarios: list[Scenario]) -> dict:
    """三情景合起来看：结论在哪几种情形下会变。"""
    recs = {s.kind: s.recommended_option_id for s in scenarios}
    distinct = {v for v in recs.values() if v}
    normal = recs.get("normal")
    return {
        "recommendations": recs,
        "stable_across_scenarios": len(distinct) <= 1,
        "changed_in": [k for k, v in recs.items() if v and v != normal],
        "note": "情景变化是假设推演（±15% 成本/工期、+30% 困难偏差），不是预测。",
    }
