"""评估案例集（SDA-DEP-003）：30 个小型决策案例 + 自动评估。

指标对齐 docs/DATASET-final.md：硬约束满足率、条件变化正确率、第三方案来源完整度、
推荐稳定性、拒答/不确定性质量。
"""

from __future__ import annotations

from senta.decision import DecisionEngine
from senta.domain.context import (
    Constraint,
    ConstraintKind,
    DecisionContext,
    Goal,
    Option,
    Preference,
    Unknown,
)

_DIRECTIONS = {
    "value": "max", "feasibility": "max", "cost": "min", "risk": "min",
    "time": "min", "quality": "max",
}


def _opt(name: str, **attributes) -> dict:
    return {"name": name, "attributes": attributes}


def _hard(statement: str, attribute: str, op: str, value) -> dict:
    return {"statement": statement,
            "check": {"attribute": attribute, "op": op, "value": value}}


def _soft(statement: str, attribute: str | None = None, op: str = "<=", value=None) -> dict:
    check = {"attribute": attribute, "op": op, "value": value} if attribute else None
    return {"statement": statement, "check": check}


def _unknown(question: str, blocking: bool = False) -> dict:
    return {"question": question, "blocking": blocking}


def _case(
    case_id: str,
    problem: str,
    options: list[dict],
    weights: dict[str, float],
    hard: list[dict],
    soft: list[dict] | None = None,
    unknowns: list[dict] | None = None,
    expectations: dict | None = None,
) -> dict:
    return {
        "id": case_id,
        "problem": problem,
        "context": DecisionContext(
            decision_id=f"EVAL-{case_id}",
            project_id="EVAL",
            problem=problem,
            goals=[Goal(goal_id="G1", statement=problem)],
            preferences=[
                Preference(preference_id=f"P-{dim}", dimension=dim, weight=w,
                           direction=_DIRECTIONS.get(dim, "max"))
                for dim, w in weights.items()
            ],
            constraints=[
                Constraint(constraint_id=f"C-{i}", kind=ConstraintKind.HARD,
                           statement=c["statement"], check=c["check"])
                for i, c in enumerate(hard)
            ] + [
                Constraint(constraint_id=f"S-{i}", kind=ConstraintKind.SOFT,
                           statement=c["statement"], check=c.get("check"))
                for i, c in enumerate(soft or [])
            ],
            options=[
                Option(option_id=f"O{i + 1}", name=o["name"],
                       description=o.get("description", ""), attributes=o["attributes"])
                for i, o in enumerate(options)
            ],
            unknowns=[
                Unknown(unknown_id=f"U{i + 1}", question=u["question"],
                        blocking=u.get("blocking", False))
                for i, u in enumerate(unknowns or [])
            ],
        ),
        "expectations": expectations or {},
    }


CASES: list[dict] = [
    _case("001", "社团活动预算一万选方案",
          [_opt("讲座", budget=4000, value=60, risk=20, feasibility=90, weeks=2),
           _opt("拓展", budget=12000, value=80, risk=60, feasibility=70, weeks=1),
           _opt("市集", budget=8000, value=90, risk=40, feasibility=80, weeks=3)],
          {"value": 0.3, "cost": 0.2, "risk": 0.2, "feasibility": 0.2, "time": 0.1},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "讲座", "eliminated": ["拓展"]}),
    _case("002", "全部方案超预算",
          [_opt("A", budget=12000, value=60, risk=20, feasibility=90),
           _opt("B", budget=15000, value=80, risk=30, feasibility=70)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"no_recommendation": True}),
    _case("003", "资料缺失不得臆造",
          [_opt("缺预算", value=50, risk=30),
           _opt("完整", budget=5000, value=60, risk=20)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "完整", "unknown_dimension_for": "缺预算"}),
    _case("004", "阻断性未知需确认",
          [_opt("A", budget=3000, value=50, risk=20),
           _opt("B", budget=6000, value=80, risk=30)],
          {"value": 0.6, "cost": 0.4},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          unknowns=[_unknown("A 的报价是否含税", blocking=True)],
          expectations={"third_option_kind": "gather_info", "pending_confirmations": True}),
    _case("005", "权重变化改变推荐",
          [_opt("便宜慢", budget=2000, value=40, risk=20, time=10),
           _opt("贵快好", budget=9000, value=90, risk=30, time=2)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "贵快好", "under_cost_heavy": "便宜慢"}),
    _case("006", "两方案并列选综合",
          [_opt("X", budget=5000, value=70, risk=30),
           _opt("Y", budget=5000, value=75, risk=30)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "Y"}),
    _case("007", "软约束惩罚生效",
          [_opt("守规", budget=4000, value=70, risk=30, weeks=3),
           _opt("超期", budget=4000, value=70, risk=30, weeks=8)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          soft=[_soft("周期<=4周", "weeks", "<=", 4)],
          expectations={"recommended": "守规"}),
    _case("008", "时间硬约束淘汰",
          [_opt("快", budget=4000, value=60, weeks=2),
           _opt("慢", budget=4000, value=90, weeks=9)],
          {"value": 0.6, "time": 0.4},
          [_hard("周期<=4周", "weeks", "<=", 4)],
          expectations={"recommended": "快", "eliminated": ["慢"]}),
    _case("009", "风险优先分支翻转",
          [_opt("高收益高风险", budget=6000, value=95, risk=80),
           _opt("稳健", budget=6000, value=70, risk=10)],
          {"value": 0.5, "risk": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "高收益高风险", "risk_first": "稳健"}),
    _case("010", "反方审查指出分差小",
          [_opt("P", budget=5000, value=72, risk=30),
           _opt("Q", budget=5100, value=71, risk=30),
           _opt("R", budget=9000, value=50, risk=30)],
          {"value": 0.6, "cost": 0.4},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"adversarial_mentions_gap": True}),
    _case("011", "单一方案无法比较",
          [_opt("唯一", budget=5000, value=70)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"no_third_option": True}),
    _case("012", "预算削减淘汰中档",
          [_opt("低", budget=3000, value=50, risk=20),
           _opt("中", budget=7000, value=80, risk=30),
           _opt("高", budget=11000, value=95, risk=40)],
          {"value": 0.5, "cost": 0.3, "risk": 0.2},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "中", "under_budget_5000": "低"}),
    _case("013", "等权无偏好（并列确定性决胜）",
          [_opt("A", budget=4000, value=60),
           _opt("B", budget=6000, value=80)],
          {},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "A"}),
    _case("014", "方向 min 的权重",
          [_opt("短", budget=5000, value=60, time=1),
           _opt("长", budget=5000, value=90, time=10)],
          {"value": 0.5, "time": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "长"}),
    _case("015", "多约束同时淘汰",
          [_opt("合规", budget=5000, weeks=3, value=70),
           _opt("超预算", budget=20000, weeks=2, value=90),
           _opt("超时间", budget=5000, weeks=20, value=90)],
          {"value": 0.5, "time": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000),
           _hard("周期<=4周", "weeks", "<=", 4)],
          expectations={"recommended": "合规", "eliminated": ["超预算", "超时间"]}),
    # 016 原先把预算上限设在 10000，首选 8000 已占 80%，属于「组合会更贵」的处境，
    # 2.0.0 起这类处境会经 F24.3 换成「缩小规模」。为了让「组合」本身仍被覆盖，
    # 这里把上限放宽到 20000，让两方案有真正的组合空间。
    _case("016", "两方案互补时给组合",
          [_opt("先做A", budget=4000, value=60, risk=20),
           _opt("先做B", budget=8000, value=85, risk=40)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=20000", "budget", "<=", 20000)],
          expectations={"third_option_kind": "combine"}),
    _case("017", "条件不变时说明理由",
          [_opt("A", budget=3000, value=60, risk=20),
           _opt("B", budget=9000, value=90, risk=40)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "B"}),
    _case("018", "成本优先分支",
          [_opt("贵", budget=9500, value=95),
           _opt("廉", budget=2000, value=60)],
          {"value": 0.7, "cost": 0.3},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "贵", "cost_first": "廉"}),
    _case("019", "未知不阻断仍记录",
          [_opt("A", budget=4000, value=70),
           _opt("B", budget=6000, value=80)],
          {"value": 0.6, "cost": 0.4},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          unknowns=[_unknown("A 的报价是否含税")],
          expectations={"recommended": "B"}),
    _case("020", "零权重退化为等权",
          [_opt("A", budget=4000, value=60),
           _opt("B", budget=6000, value=80)],
          {"value": 0.0, "cost": 0.0},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "B"}),
    _case("021", "大型项目三方案",
          [_opt("自建", budget=50000, value=90, risk=60, feasibility=50, time=24),
           _opt("外包", budget=30000, value=75, risk=45, feasibility=80, time=12),
           _opt("混合", budget=40000, value=85, risk=35, feasibility=70, time=16)],
          {"value": 0.25, "cost": 0.25, "risk": 0.2, "feasibility": 0.2, "time": 0.1},
          [_hard("预算<=80000", "budget", "<=", 80000),
           _hard("周期<=24周", "time", "<=", 24)],
          expectations={"recommended": "混合"}),
    _case("022", "小团队工具选型",
          [_opt("方案一", budget=0, value=60, risk=10, feasibility=95),
           _opt("方案二", budget=500, value=85, risk=25, feasibility=75)],
          {"value": 0.55, "cost": 0.2, "risk": 0.15, "feasibility": 0.1},
          [_hard("预算<=1000", "budget", "<=", 1000)],
          expectations={"recommended": "方案二"}),
    _case("023", "五维加权全覆盖选型",
          [_opt("均衡", budget=6000, value=80, risk=30, feasibility=85, time=6),
           _opt("偏科", budget=3000, value=55, risk=25, feasibility=95, time=8)],
          {"value": 0.5, "cost": 0.15, "risk": 0.15, "feasibility": 0.15, "time": 0.05},
          [_hard("预算<=10000", "budget", "<=", 10000),
           _hard("周期<=8周", "time", "<=", 8)],
          expectations={"recommended": "均衡"}),
    _case("024", "硬约束下界淘汰",
          [_opt("达标", budget=5000, value=70, feasibility=80),
           _opt("不达标", budget=5000, value=95, feasibility=40)],
          {"value": 0.7, "feasibility": 0.3},
          [_hard("可行性>=60", "feasibility", ">=", 60)],
          expectations={"recommended": "达标", "eliminated": ["不达标"]}),
    _case("025", "完全并列确定性决胜",
          [_opt("甲", budget=5000, value=70, risk=30),
           _opt("乙", budget=5000, value=70, risk=30)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "甲", "reproducible": True}),
    _case("026", "两次评估可复现（同哈希）",
          [_opt("A", budget=4000, value=65, risk=25),
           _opt("B", budget=7000, value=85, risk=35)],
          {"value": 0.6, "cost": 0.4},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "B", "reproducible": True}),
    _case("027", "无变化模拟不谎报",
          [_opt("稳", budget=5000, value=75, risk=30),
           _opt("变", budget=6000, value=80, risk=35)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "变",
                        "simulate_no_change": {"preferences": {"cost": 0.5}}}),
    _case("028", "权重变化模拟如实报告",
          [_opt("便宜慢", budget=2000, value=40, risk=20, time=10),
           _opt("贵快好", budget=9000, value=90, risk=30, time=2)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"recommended": "贵快好",
                        "simulate_reports_change": {"preferences": {"cost": 0.9},
                                                    "expect": "便宜慢"}}),
    _case("029", "双软约束累积惩罚",
          [_opt("双守规", budget=4000, value=70, risk=30, weeks=3, risk2=20),
           _opt("双超", budget=4000, value=70, risk=30, weeks=8, risk2=60)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          soft=[_soft("周期<=4周", "weeks", "<=", 4),
                _soft("风险<=40", "risk2", "<=", 40)],
          expectations={"recommended": "双守规"}),
    _case("030", "全淘汰加阻断未知仍给路径",
          [_opt("A", budget=12000, value=60, risk=20),
           _opt("B", budget=15000, value=80, risk=30)],
          {"value": 0.5, "cost": 0.5},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          unknowns=[_unknown("是否有追加预算的可能", blocking=True)],
          expectations={"no_recommendation": True, "third_option_kind": "gather_info"}),
    _case("031", "首选贴着预算上限时第三方案改给缩小规模",
          [_opt("大办", budget=9500, value=90, risk=40),
           _opt("小办", budget=3000, value=50, risk=15)],
          {"value": 0.6, "cost": 0.4},
          [_hard("预算<=10000", "budget", "<=", 10000)],
          expectations={"third_option_kind": "scale_down", "revision_applied": True}),
]


def _check_result_shape(case, result) -> list[tuple[bool, str]]:
    """结果形状类期望：只看本次评估产物，不跑额外引擎调用。"""
    expectations = case["expectations"]
    checks: list[tuple[bool, str]] = []

    if "recommended" in expectations:
        name = next((r.option_name for r in result.score_rows
                     if r.option_id == result.recommended_option_id), None)
        checks.append((name == expectations["recommended"],
                       f"推荐应为 {expectations['recommended']}，实际 {name}"))
    if "eliminated" in expectations:
        eliminated = {r.option_name for r in result.score_rows if r.eliminated}
        checks.append((set(expectations["eliminated"]) <= eliminated,
                       f"应淘汰 {expectations['eliminated']}，实际 {eliminated}"))
    if expectations.get("no_recommendation"):
        checks.append((result.recommended_option_id is None, "应无可行方案"))
    if expectations.get("no_third_option"):
        checks.append((result.third_option is None, "单方案不应生成第三方案"))
    if "third_option_kind" in expectations:
        kind = str(result.third_option.kind) if result.third_option else None
        checks.append((kind == expectations["third_option_kind"],
                       f"第三方案类型应为 {expectations['third_option_kind']}，实际 {kind}"))
    if expectations.get("revision_applied"):
        # F24.3：回环不是"内部优化"，必须留下可见记录
        checks.append((bool(result.revisions), "应记录一次回环修正"))
    if expectations.get("pending_confirmations"):
        checks.append((bool(result.pending_confirmations), "应有待确认项"))
    if "unknown_dimension_for" in expectations:
        row = next(r for r in result.score_rows
                   if r.option_name == expectations["unknown_dimension_for"])
        checks.append((any(s < 0 for s in row.dimension_scores.values()),
                       "缺失属性维度应标记为未知而非 0 分"))
    return checks


def _check_dynamic(engine, case, result) -> list[tuple[bool, str]]:
    """动态类期望：复现性、情景模拟、自决分支——需要再跑引擎。"""
    context = case["context"]
    expectations = case["expectations"]
    checks: list[tuple[bool, str]] = []

    if expectations.get("reproducible"):
        again = engine.evaluate(context)
        checks.append((
            again.recommended_option_id == result.recommended_option_id
            and again.reproducible_hash == result.reproducible_hash,
            "相同输入两次评估必须同推荐同哈希（可复现）",
        ))
    if "simulate_no_change" in expectations:
        _, changed, _ = engine.simulate(context, "无变化",
                                        expectations["simulate_no_change"])
        checks.append((changed is False, f"相同权重模拟不得谎报变化（changed={changed}）"))
    if "simulate_reports_change" in expectations:
        spec = expectations["simulate_reports_change"]
        scenario, changed, _ = engine.simulate(context, "权重变化", spec)
        name = next((r.option_name for r in scenario.score_rows
                     if r.option_id == scenario.recommended_option_id), None)
        checks.append((changed is True and name == spec.get("expect"),
                       f"权重变化应如实报告且推荐变为 {spec.get('expect')}，"
                       f"实际 changed={changed} name={name}"))
    if "under_cost_heavy" in expectations:
        expected = expectations["under_cost_heavy"]
        scenario, _, _ = engine.simulate(context, "成本优先",
                                         {"preferences": {"cost": 0.9}})
        name = next((r.option_name for r in scenario.score_rows
                     if r.option_id == scenario.recommended_option_id), None)
        checks.append((name == expected, f"成本权重 0.9 时应推荐 {expected}，实际 {name}"))
    if "under_budget_5000" in expectations:
        expected = expectations["under_budget_5000"]
        budget_checks = {
            c.constraint_id: {"check": {"attribute": "budget", "op": "<=", "value": 5000}}
            for c in context.constraints
            if c.check and c.check.get("attribute") == "budget"
        }
        scenario, _, _ = engine.simulate(
            context, "预算5000", {"constraints": budget_checks},
        )
        name = next((r.option_name for r in scenario.score_rows
                     if r.option_id == scenario.recommended_option_id), None)
        checks.append((name == expected, f"预算 5000 时应推荐 {expected}，实际 {name}"))
    for key, strategy in (("risk_first", "risk_first"), ("cost_first", "cost_first")):
        if key in expectations:
            expected = expectations[key]
            branches, _, _, _ = engine.self_decide(
                context, strategies=["baseline", strategy])
            branch = next(b for b in branches if str(b.strategy) == strategy)
            name = next((r.option_name for r in branch.score_rows
                         if r.option_id == branch.recommended_option_id), None)
            checks.append((name == expected,
                           f"{strategy} 分支应推荐 {expected}，实际 {name}"))
    if expectations.get("adversarial_mentions_gap"):
        branches, _, _, _ = engine.self_decide(context, strategies=["adversarial"])
        checks.append((any("分差" in f for f in branches[0].adversarial_findings),
                       "反方审查应指出分差过小"))
    return checks


def run_evaluation() -> dict:
    """运行全部案例，返回通过率与失败详情。"""
    engine = DecisionEngine()
    passed, failures = 0, []
    for case in CASES:
        try:
            result = engine.evaluate(case["context"])
            checks = (_check_result_shape(case, result)
                      + _check_dynamic(engine, case, result))
            failed = [msg for ok_, msg in checks if not ok_]
            if failed:
                failures.append({"case": case["id"], "failures": failed})
            else:
                passed += 1
        except Exception as exc:  # 案例运行异常也算失败
            failures.append({"case": case["id"], "failures": [f"异常: {exc}"]})
    return {
        "total": len(CASES),
        "passed": passed,
        "pass_rate": round(passed / max(1, len(CASES)), 4),
        "failures": failures,
    }
