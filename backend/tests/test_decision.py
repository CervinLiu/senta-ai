"""决策引擎测试：约束淘汰、评分、第三方案、情景重算、多次自决与综合。

全部本地运行，不依赖模型与网络。
"""

from __future__ import annotations

from senta.decision import DecisionEngine
from senta.decision.constraints import check_constraint
from senta.decision.scenarios import compare_with_baseline, run_scenario
from senta.decision.self_decide import run_self_decide, synthesize
from senta.domain.context import ConstraintKind


def test_hard_constraint_eliminates_over_budget(sample_context):
    engine = DecisionEngine()
    rows, violations = engine.filter(sample_context)
    names = [r.option_name for r in rows if r.eliminated]
    assert "方案B：户外拓展" in names
    reason = next(v for v in violations if v["option_id"] == "O2")
    assert any("budget" in x["reason"] for x in reason["violations"])


def test_constraint_missing_attribute_not_fabricated(sample_context):
    option = sample_context.options[0]
    constraint = sample_context.constraints[0]
    ok, reason = check_constraint(option, constraint)
    assert ok is True
    option2 = sample_context.options[0].model_copy(deep=True)
    option2.attributes.pop("budget")
    ok2, reason2 = check_constraint(option2, constraint)
    assert ok2 is False
    assert "无法验证" in reason2


def test_scoring_recommends_best_alive_option(sample_context):
    engine = DecisionEngine()
    result = engine.evaluate(sample_context)
    assert result.recommended_option_id == "O1"
    # 得分在 0-1 之间且排序正确
    alive = [r for r in result.score_rows if not r.eliminated]
    assert alive[0].total_score >= alive[1].total_score
    assert all(0.0 <= r.total_score <= 1.0 for r in alive)


def test_score_reproducibility(sample_context):
    engine = DecisionEngine()
    r1 = engine.evaluate(sample_context)
    r2 = engine.evaluate(sample_context)
    assert r1.reproducible_hash == r2.reproducible_hash


def test_third_option_has_provenance(sample_context):
    engine = DecisionEngine()
    result = engine.evaluate(sample_context)
    third = result.third_option
    assert third is not None
    assert third.source_option_ids  # 来源
    assert third.cost and third.applicable_when and third.fails_when  # 代价/适用/失效
    # 自 2.0.0 起，第三方案必须说清"谁生成的、用的什么策略"，且不能冒充模型输出
    assert third.provenance["generated_by"] == "decision.third_option"
    assert third.provenance["is_model_generated"] is False


def test_third_option_switches_when_leader_is_near_the_cap(sample_context):
    """F24.3：首选已占掉预算上限的 80%，组合会更贵 → 换成缩小规模，并留下回环记录。"""
    engine = DecisionEngine()
    result = engine.evaluate(sample_context)
    kind = str(result.third_option.kind)
    assert kind == "scale_down"
    assert result.revisions and result.revisions[0]["replaced"]["kind"] == "combine"


def test_scenario_budget_cut_changes_recommendation(sample_context):
    engine = DecisionEngine()
    # 基线推荐 O1；把预算压到 5000 以下，O3(8000) 也被淘汰 → O1 仍胜出但理由不同
    scenario, changed, explanation = engine.simulate(
        sample_context,
        "预算削减到 5000",
        {"constraints": {"C1": {"check": {"attribute": "budget", "op": "<=", "value": 5000}}}},
    )
    eliminated = [r.option_name for r in scenario.score_rows if r.eliminated]
    assert "方案B：户外拓展" in eliminated
    assert "方案C：公益市集" in eliminated
    assert scenario.recommended_option_id == "O1"
    assert changed is False  # 推荐未变
    assert "未变" in explanation


def test_scenario_preference_change_flips_recommendation(sample_context):
    engine = DecisionEngine()
    scenario, changed, explanation = engine.simulate(
        sample_context,
        "极度重视预算（成本权重 0.9）",
        {"preferences": {"cost": 0.9}},
    )
    assert scenario.recommended_option_id == "O1"  # O1 预算最低
    assert changed is False


def test_compare_detects_change():
    from senta.domain.decision_result import Scenario, ScoreRow

    base = Scenario(
        scenario_id="s0", decision_id="d", name="base",
        score_rows=[ScoreRow(option_id="O1", option_name="A", total_score=0.8)],
        recommended_option_id="O1",
    )
    new = Scenario(
        scenario_id="s1", decision_id="d", name="new",
        score_rows=[ScoreRow(option_id="O2", option_name="B", total_score=0.9)],
        recommended_option_id="O2",
    )
    changed, explanation = compare_with_baseline(base, new)
    assert changed is True
    assert "O1" in explanation or "A" in explanation


def test_self_decide_branches_saved(sample_context):
    engine = DecisionEngine()
    branches, recommended, reasons, divergences = engine.self_decide(sample_context)
    strategies = [str(b.strategy) for b in branches]
    assert strategies == [
        "baseline", "weight_variant", "adversarial", "risk_first", "cost_first", "insufficient_info",
    ]
    assert all(b.score_rows for b in branches)
    assert recommended == "O1"
    assert any("分支推荐" in r for r in reasons)


def test_adversarial_branch_records_findings(sample_context):
    branches = run_self_decide(sample_context)
    adversarial = next(b for b in branches if str(b.strategy) == "adversarial")
    assert adversarial.adversarial_findings  # 审查意见非空


def test_synthesize_majority(sample_context):
    branches = run_self_decide(sample_context)
    recommended, reasons, divergences = synthesize(branches)
    votes = {}
    for b in branches:
        if b.recommended_option_id:
            votes[b.recommended_option_id] = votes.get(b.recommended_option_id, 0) + 1
    top = max(votes, key=votes.get)
    assert recommended == top


def test_hard_action_flag_keeps_option(sample_context):
    engine = DecisionEngine(hard_constraint_action="flag")
    rows, violations = engine.filter(sample_context)
    assert not any(r.eliminated for r in rows)
    assert any(v["action"] == "flagged" for v in violations)
    result = engine.evaluate(sample_context)
    assert any("需用户确认" in p for p in result.pending_confirmations)


def test_soft_constraint_kind_preserved(sample_context):
    kinds = {c.kind for c in sample_context.constraints}
    assert ConstraintKind.HARD in kinds and ConstraintKind.SOFT in kinds


def _mk_options(attrs_list: list[dict]) -> list:
    from senta.domain.context import Option

    return [Option(option_id=f"O{i + 1}", name=o["name"], attributes=o["attributes"])
            for i, o in enumerate(attrs_list)]


def _Ctx(options, preferences, constraints=None):
    from senta.domain.context import DecisionContext

    return DecisionContext(
        decision_id="TEST-D1", project_id="TEST-P1", problem="测试问题",
        preferences=preferences, constraints=constraints or [], options=options,
    )


def test_missing_data_flags_not_eliminates():
    """资料缺失导致"无法验证"→ 标记待确认，不得当作违规淘汰（不得臆造）。"""
    from senta.domain.context import Constraint, ConstraintKind, Preference

    options = _mk_options([
        {"name": "缺数据", "attributes": {"value": 70}},
        {"name": "完整", "attributes": {"budget": 5000, "value": 60}},
    ])
    context = _Ctx(
        options=options,
        preferences=[Preference(preference_id="P-value", dimension="value", weight=0.5),
                     Preference(preference_id="P-cost", dimension="cost", weight=0.5, direction="min")],
        constraints=[Constraint(constraint_id="C-budget", kind=ConstraintKind.HARD,
                                statement="预算<=10000",
                                check={"attribute": "budget", "op": "<=", "value": 10000})],
    )
    engine = DecisionEngine()
    result = engine.evaluate(context)
    eliminated = {r.option_name for r in result.score_rows if r.eliminated}
    assert eliminated == set()  # 没有真实违规，不淘汰
    assert result.recommended_option_id is not None
    assert any("需用户确认" in p for p in result.pending_confirmations)
    # 缺失维度记为 unknown（-1）而非 0 分
    row = next(r for r in result.score_rows if r.option_name == "缺数据")
    assert row.dimension_scores["cost"] == -1.0


def test_cost_dimension_alias_budget():
    """偏好维度 cost 在属性缺省时回退 budget（成本即预算）。"""
    from senta.domain.context import Constraint, ConstraintKind, Preference

    options = _mk_options([
        {"name": "贵", "attributes": {"budget": 9000, "value": 90}},
        {"name": "廉", "attributes": {"budget": 1000, "value": 60}},
    ])
    context = _Ctx(
        options=options,
        preferences=[Preference(preference_id="P-value", dimension="value", weight=0.5),
                     Preference(preference_id="P-cost", dimension="cost", weight=0.5, direction="min")],
        constraints=[Constraint(constraint_id="C-budget", kind=ConstraintKind.HARD,
                                statement="预算<=10000",
                                check={"attribute": "budget", "op": "<=", "value": 10000})],
    )
    engine = DecisionEngine()
    scenario, _, _ = engine.simulate(context, "极度重视成本", {"preferences": {"cost": 0.9}})
    assert scenario.recommended_option_id == "O2"  # 廉


def test_tie_break_deterministic_by_top_dimension():
    """总分并列时按最高权重维度的原始值确定性决胜，且可复现。"""
    from senta.domain.context import Preference

    options = _mk_options([
        {"name": "便宜慢", "attributes": {"budget": 2000, "value": 40}},
        {"name": "贵快好", "attributes": {"budget": 9000, "value": 90}},
    ])
    context = _Ctx(
        options=options,
        preferences=[Preference(preference_id="P-value", dimension="value", weight=0.5),
                     Preference(preference_id="P-cost", dimension="cost", weight=0.5, direction="min")],
    )
    engine = DecisionEngine()
    first = engine.evaluate(context)
    second = engine.evaluate(context)
    assert first.recommended_option_id == second.recommended_option_id == "O2"  # value 原始值高者胜
    assert any("并列" in r for r in first.reasons)
    assert first.reproducible_hash == second.reproducible_hash


def test_no_preferences_equal_weights_over_common_attributes():
    """无偏好信息：退化为共有数值属性等权，不臆造偏好。"""
    options = _mk_options([
        {"name": "A", "attributes": {"budget": 4000, "value": 60}},
        {"name": "B", "attributes": {"budget": 6000, "value": 80}},
    ])
    context = _Ctx(options=options, preferences=[])
    engine = DecisionEngine()
    result = engine.evaluate(context)
    alive = [r for r in result.score_rows if not r.eliminated]
    assert len(alive) == 2
    # 等权下两维各 0.5，A 胜在 budget（并列决胜键第一个维度）
    assert result.recommended_option_id == "O1"


def test_blocking_unknown_prevents_engine_scenario_and_branch_recommendations():
    """三条决策路径均不得以稳定排序绕过阻断性未知。"""
    from senta.domain.context import Preference, Unknown

    context = _Ctx(
        _mk_options([
            {"name": "低价值", "attributes": {"value": 20}},
            {"name": "高价值", "attributes": {"value": 80}},
        ]),
        [Preference(preference_id="P-value", dimension="value", weight=1.0)],
    )
    context.unknowns = [Unknown(unknown_id="U-blocking", question="关键许可是否可得", blocking=True)]

    engine = DecisionEngine()
    result = engine.evaluate(context)
    assert result.recommended_option_id is None
    assert result.baseline_recommended_option_id == "O2"  # 可展示暂定排序，但不是推荐
    assert any("阻断性未知" in item for item in result.pending_confirmations)

    scenario = run_scenario(context, "S-blocking", "条件不变", {})
    assert scenario.recommended_option_id is None
    changed, explanation = compare_with_baseline(scenario, scenario)
    assert changed is False and "未形成最终推荐" in explanation

    branches = run_self_decide(context)
    assert all(branch.recommended_option_id is None for branch in branches)
    recommended, reasons, _ = synthesize(branches)
    assert recommended is None and "未形成最终推荐" in reasons[0]


def test_no_numeric_attributes_prevents_engine_scenario_and_branch_recommendations():
    """不得把无属性候选的 ID 排序、softmax 或模型猜测伪装成推荐。"""
    from senta.domain.context import Preference

    context = _Ctx(
        _mk_options([
            {"name": "方案甲", "attributes": {"说明": "待报价"}},
            {"name": "方案乙", "attributes": {"说明": "待调研"}},
        ]),
        [Preference(preference_id="P-value", dimension="value", weight=1.0)],
    )

    result = DecisionEngine().evaluate(context)
    assert result.recommended_option_id is None
    assert result.baseline_recommended_option_id == "O1"
    assert any("可比较的数值" in item for item in result.pending_confirmations)
    assert all(row.dimension_scores["value"] == -1.0 for row in result.score_rows)

    assert run_scenario(context, "S-no-data", "无数据情景", {}).recommended_option_id is None
    assert all(branch.recommended_option_id is None for branch in run_self_decide(context))


def test_result_uses_raw_fact_source_ids_not_fact_ids():
    """决策结果引用真实 evidence/message 来源，不把上下文 Fact ID 冒充证据。"""
    from senta.domain.context import Fact, Preference

    context = _Ctx(
        _mk_options([
            {"name": "A", "attributes": {"value": 40}},
            {"name": "B", "attributes": {"value": 80}},
        ]),
        [Preference(preference_id="P-value", dimension="value", weight=1.0)],
    )
    context.facts = [
        Fact(
            fact_id="F-not-an-evidence-id",
            statement="报价已经确认",
            source_ids=["E-P-2026-000001-0001", "conversation:M-C-1-000001"],
        )
    ]
    result = DecisionEngine().evaluate(context)
    assert result.evidence_refs == ["E-P-2026-000001-0001", "conversation:M-C-1-000001"]
    assert "F-not-an-evidence-id" not in result.evidence_refs
