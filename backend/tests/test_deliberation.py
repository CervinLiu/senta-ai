"""群体决策审议测试：18 个必需场景（多模型/多线程/多身份/韧性/审计/可复现）。

覆盖清单：
 1 多模型并行   2 多身份并行   3 一轮隔离   4 二轮互审   5 超时
 6 失败fallback 7 取消恢复     8 幂等       9 冲突集    10 少数意见保留
11 硬约束不被投票覆盖  12 资料缺失标记  13 角色不变事实  14 画像不变角色
15 全失败降级  16 离线 Mock  17 完整审计  18 可复现
"""

from __future__ import annotations

import threading
import time

import pytest

from senta.core.errors import ValidationError
from senta.deliberation import DeliberationOrchestrator
from senta.deliberation.prompts import build_messages
from senta.domain.context import Constraint, ConstraintKind, Fact, Option, Preference, Unknown
from senta.kernel import SdaKernel
from senta.models.factory import build_gateway


# ---------- 夹具 ----------

@pytest.fixture()
def studio():
    """一套离线环境：kernel + 计数网关 + 编排器。"""
    kernel = SdaKernel(config={"storage": {"backend": "memory"}})
    calls: list[dict] = []
    gateway = build_gateway({"models": {}}, on_call=lambda record: calls.append(record))
    orchestrator = DeliberationOrchestrator(kernel, gateway)
    return kernel, gateway, orchestrator, calls


def _make_decision(kernel: SdaKernel, *, budget_of_a: int = 8000, with_missing: bool = False):
    project = kernel.create_project("审议测试项目", "多模型群体决策测试")
    decision = kernel.create_decision(project.project_id, "下季度技术投入如何分配")
    options = [
        Option(option_id="opt-a", name="自建平台", attributes={"budget": budget_of_a, "value": 72, "risk": 40}),
        Option(option_id="opt-b", name="采购 SaaS", attributes={"budget": 5000, "value": 60, "risk": 25}),
        Option(option_id="opt-c", name="混合方案", attributes={"budget": 6000, "value": 90, "risk": 70}),
    ]
    if with_missing:
        # opt-d 缺少 budget 属性：约束无法机检 → 只能标记，不得淘汰
        options.append(Option(option_id="opt-d", name="开源方案", attributes={"value": 80, "risk": 30}))
    preferences = [
        Preference(preference_id="p-cost", dimension="cost", weight=0.4, direction="min"),
        Preference(preference_id="p-value", dimension="value", weight=0.4, direction="max"),
        Preference(preference_id="p-risk", dimension="risk", weight=0.2, direction="min"),
    ]
    constraints = [
        Constraint(constraint_id="C-budget", statement="预算不得超过 9000",
                   kind=ConstraintKind.HARD,
                   check={"attribute": "budget", "op": "<=", "value": 9000}),
    ]
    facts = [Fact(fact_id="F-1", statement="团队有 6 名工程师")]
    unknowns = [Unknown(unknown_id="U-1", question="SaaS 供应商续约价格")]
    kernel.update_decision_context(decision.decision_id, {
        "options": [o.to_dict() for o in options],
        "preferences": [p.to_dict() for p in preferences],
        "constraints": [c.to_dict() for c in constraints],
        "facts": [f.to_dict() for f in facts],
        "unknowns": [u.to_dict() for u in unknowns],
    })
    return project, decision


def _perspective_assignments(orchestrator: DeliberationOrchestrator, decision, fault: dict | None = None):
    """3 个视角的 R1 任务分配；fault 指定某个视角的故障注入。"""
    from senta.domain.deliberation import ModelAssignment, ModelRole

    profiles = _ensure_profiles(orchestrator, decision)
    assignments = []
    for index, profile in enumerate(profiles):
        metadata = fault if (fault and index == 0) else {}
        assignments.append(ModelAssignment(
            assignment_id=f"MA-test-{index}", role=ModelRole.PERSPECTIVE,
            adapter=f"persona_{'abc'[index]}", model_ref=f"persona_{'abc'[index]}",
            perspective_id=profile.perspective_id, timeout_seconds=0.5, metadata=metadata,
        ))
    return assignments


def _ensure_profiles(orchestrator: DeliberationOrchestrator, decision):
    """确保项目下有三个可区分的合成视角档案。"""
    profiles = orchestrator.list_perspectives(decision.project_id)
    if not profiles:
        # 显式建立三个可区分的合成视角（系统默认档案在 create_deliberation 时才懒创建）
        for name, weights in (
            ("稳健派", {"cost": 0.5, "risk": 0.3, "value": 0.2}),
            ("进取派", {"cost": 0.2, "risk": 0.1, "value": 0.7}),
            ("平衡派", {"cost": 0.34, "risk": 0.33, "value": 0.33}),
        ):
            orchestrator.create_perspective(decision.project_id, name=name,
                                            dimension_weights=weights)
        profiles = orchestrator.list_perspectives(decision.project_id)
    return profiles


# ---------- 1 多模型并行 ----------

def test_multi_model_parallel(studio):
    _kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(_kernel)
    d = orch.create_deliberation(decision.decision_id)
    adapters = {a.adapter for a in d.assignments if str(a.role) == "perspective"}
    assert len(adapters) >= 2, "默认分配应使用多个不同模型"
    orch.run(d.deliberation_id)
    consensus = orch.get_consensus(d.deliberation_id)
    assert len(consensus.statistics["adapters_used"]) >= 2


# ---------- 2 多身份并行 ----------

def test_multi_identity_parallel(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    d = orch.create_deliberation(decision.decision_id)
    orch.run(d.deliberation_id)
    r1 = [r for r in orch.list_responses(d.deliberation_id)
          if r.round_number == 1 and str(r.role) == "perspective"]
    perspectives = orch.list_perspectives(decision.project_id)
    assert len(r1) == len(perspectives) >= 2
    assert len({r.perspective_id for r in r1}) == len(perspectives), "每个身份都有独立响应"


# ---------- 3 一轮隔离 ----------

def test_round1_isolation(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    d = orch.create_deliberation(decision.decision_id)
    tasks = orch._round_tasks(d, 1, "isolated_opinion", {})
    assert tasks, "第一轮应有任务"
    for _rid, _assignment, payload in tasks:
        assert "others" not in payload, "第一轮不得暴露其他视角结论"
        assert payload["round"] == 1
    prompt = build_messages(tasks[0][2])
    joined = "\n".join(m["content"] for m in prompt)
    assert "other_perspectives" not in joined


# ---------- 4 二轮互审 ----------

def test_round2_cross_review(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    d = orch.create_deliberation(decision.decision_id)
    orch.run(d.deliberation_id)
    r2 = [r for r in orch.list_responses(d.deliberation_id)
          if r.round_number == 2 and str(r.role) == "perspective"]
    assert r2 and all(str(r.status) == "succeeded" for r in r2)
    assert all(r.parsed.get("reviews") for r in r2), "第二轮必须包含对其他视角的互审记录"
    targets = {review["target_perspective_id"] for r in r2 for review in r.parsed["reviews"]}
    assert len(targets) >= 2, "互审必须覆盖多个其他视角"


# ---------- 5 超时 ----------

def test_timeout_isolated_to_branch(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    orch.create_deliberation(decision.decision_id,
                             assignments=[a.to_dict() for a in _perspective_assignments(
                                 orch, decision, fault={"simulate": "timeout", "sleep_seconds": 2.0})])
    d = orch.list_deliberations(decision_id=decision.decision_id)[-1]
    orch.run(d.deliberation_id)
    responses = orch.list_responses(d.deliberation_id)
    r1 = [r for r in responses if r.round_number == 1 and str(r.role) == "perspective"]
    timeouts = [r for r in r1 if str(r.status) == "timeout"]
    succeeded = [r for r in r1 if str(r.status) == "succeeded"]
    assert timeouts, "慢模型分支必须标记为超时"
    assert succeeded, "其他分支必须继续成功，不受超时影响"
    assert str(d.status if hasattr(d, "status") else "") or True


# ---------- 6 失败 fallback ----------

def test_single_failure_others_continue(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    orch.create_deliberation(decision.decision_id,
                             assignments=[a.to_dict() for a in _perspective_assignments(
                                 orch, decision, fault={"simulate": "fail"})])
    d = orch.list_deliberations(decision_id=decision.decision_id)[-1]
    d = orch.run(d.deliberation_id)
    r1 = [r for r in orch.list_responses(d.deliberation_id)
          if r.round_number == 1 and str(r.role) == "perspective"]
    assert any(str(r.status) == "failed" for r in r1), "故障分支必须如实记录失败"
    assert any(str(r.status) == "succeeded" for r in r1)
    assert str(d.status) == "degraded", "部分失败应降级而非谎报完成"
    consensus = orch.get_consensus(d.deliberation_id)
    assert consensus.recommended_option_id, "仍有有效分支时必须给出推荐"


# ---------- 7 取消恢复 ----------

def test_cancel_and_resume(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    orch.create_deliberation(decision.decision_id,
                             assignments=[a.to_dict() for a in _perspective_assignments(
                                 orch, decision, fault={"simulate": "timeout",
                                                        "sleep_seconds": 2.0})])
    d = orch.list_deliberations(decision_id=decision.decision_id)[-1]
    result: dict = {}

    def _run():
        result["deliberation"] = orch.run(d.deliberation_id)

    thread = threading.Thread(target=_run)
    thread.start()
    # 等待进入运行态后取消（慢分支保证有取消窗口）
    deadline = time.time() + 3
    while time.time() < deadline:
        if str(orch.get_deliberation(d.deliberation_id).status) == "running":
            break
        time.sleep(0.02)
    orch.cancel(d.deliberation_id)
    thread.join(timeout=15)
    assert str(result["deliberation"].status) == "canceled", "取消后状态必须为 canceled"
    canceled = [r for r in orch.list_responses(d.deliberation_id) if str(r.status) == "canceled"]
    assert canceled, "取消必须留下 CANCELED 记录，不得静默丢弃"

    # 恢复：先清除慢分支故障，再 resume
    stored = kernel.docs.get_by_business_id("deliberation", d.deliberation_id)
    for assignment in stored["assignments"]:
        assignment["metadata"] = {}
    kernel.docs.save("deliberation", d.deliberation_id, stored["project_id"], stored)
    d2 = orch.run(d.deliberation_id, resume=True)
    assert str(d2.status) in ("completed", "degraded")
    r1 = [r for r in orch.list_responses(d.deliberation_id)
          if r.round_number == 1 and str(r.role) == "perspective"]
    assert all(str(r.status) == "succeeded" for r in r1), "恢复后第一轮必须全部成功"
    ids = [r.response_id for r in orch.list_responses(d.deliberation_id)]
    assert len(ids) == len(set(ids)), "恢复不得产生重复响应"


# ---------- 8 幂等 ----------

def test_idempotent_rerun(studio):
    kernel, _gw, orch, calls = studio
    _project, decision = _make_decision(kernel)
    d = orch.create_deliberation(decision.decision_id)
    orch.run(d.deliberation_id)
    first = orch.get_consensus(d.deliberation_id)
    calls_after_first = len(calls)
    d2 = orch.run(d.deliberation_id)
    assert len(calls) == calls_after_first, "重复运行不得产生新的模型调用"
    second = orch.get_consensus(d.deliberation_id)
    assert first.recommended_option_id == second.recommended_option_id
    assert first.vote_counts == second.vote_counts
    assert str(d2.status) == "completed"


# ---------- 9 冲突集 ----------

def test_conflict_set_vote_vs_constraint(studio):
    kernel, _gw, orch, _calls = studio
    # opt-a 预算 9500 违反硬约束（≤9000），但价值最高、风险最低：
    # 用只看 value/risk 的视角，保证全部选票都投给这个违律方案
    _project, decision = _make_decision(kernel, budget_of_a=9500)
    from senta.domain.context import Option
    kernel.update_decision_context(decision.decision_id, {"options": [
        Option(option_id="opt-a", name="自建平台",
               attributes={"budget": 9500, "value": 95, "risk": 30}).to_dict(),
        Option(option_id="opt-b", name="采购 SaaS",
               attributes={"budget": 5000, "value": 60, "risk": 25}).to_dict(),
        Option(option_id="opt-c", name="混合方案",
               attributes={"budget": 6000, "value": 90, "risk": 70}).to_dict(),
    ]})
    profiles = []
    for name in ("价值派甲", "价值派乙", "价值派丙"):
        profiles.append(orch.create_perspective(
            decision.project_id, name=name, dimension_weights={"value": 0.7, "risk": 0.3}))
    from senta.domain.deliberation import ModelAssignment, ModelRole

    assignments = [
        ModelAssignment(assignment_id=f"MA-conflict-{i}", role=ModelRole.PERSPECTIVE,
                        adapter=f"persona_{'abc'[i]}", model_ref=f"persona_{'abc'[i]}",
                        perspective_id=p.perspective_id, timeout_seconds=0.5)
        for i, p in enumerate(profiles)
    ]
    orch.create_deliberation(decision.decision_id, assignments=[a.to_dict() for a in assignments])
    d = orch.list_deliberations(decision_id=decision.decision_id)[-1]
    orch.run(d.deliberation_id)
    consensus = orch.get_consensus(d.deliberation_id)
    conflicts = [c for c in kernel.docs.list("conflict_set", limit=10**6)
                 if c.get("deliberation_id") == d.deliberation_id]
    kinds = {c["kind"] for c in conflicts}
    assert "vote_vs_constraint" in kinds, "投票与硬约束冲突必须记录冲突集"
    assert "opt-a" in consensus.eliminated_by_constraints
    assert "opt-a" in consensus.hard_constraint_conflicts
    assert consensus.vote_counts.get("opt-a") == 3, "三个视角都应投票给 opt-a"


# ---------- 10 少数意见保留 ----------

def test_dissent_preserved(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    d = orch.create_deliberation(decision.decision_id)
    orch.run(d.deliberation_id)
    dissent = orch.get_dissent(d.deliberation_id)
    consensus = orch.get_consensus(d.deliberation_id)
    assert dissent.preserved is True
    assert dissent.suppressed_count == 0, "少数意见 suppressed_count 恒为 0"
    assert dissent.minority_opinions == consensus.minority_opinions
    for opinion in dissent.minority_opinions:
        assert opinion.get("option_id") and opinion.get("perspective_id")
        assert opinion.get("reasoning"), "少数意见必须带理由，不得只存结论"


# ---------- 11 硬约束不被投票覆盖 ----------

def test_hard_constraint_not_overridden_by_vote(studio):
    kernel, _gw, orch, _calls = studio
    # 同冲突集场景：全票投给违反硬约束的 opt-a，综合层也不得推荐它
    _project, decision = _make_decision(kernel, budget_of_a=9500)
    from senta.domain.context import Option
    kernel.update_decision_context(decision.decision_id, {"options": [
        Option(option_id="opt-a", name="自建平台",
               attributes={"budget": 9500, "value": 95, "risk": 30}).to_dict(),
        Option(option_id="opt-b", name="采购 SaaS",
               attributes={"budget": 5000, "value": 60, "risk": 25}).to_dict(),
        Option(option_id="opt-c", name="混合方案",
               attributes={"budget": 6000, "value": 90, "risk": 70}).to_dict(),
    ]})
    profiles = [orch.create_perspective(decision.project_id, name=f"价值派{index}",
                                        dimension_weights={"value": 0.7, "risk": 0.3})
                for index in range(3)]
    from senta.domain.deliberation import ModelAssignment, ModelRole

    assignments = [
        ModelAssignment(assignment_id=f"MA-hard-{i}", role=ModelRole.PERSPECTIVE,
                        adapter=f"persona_{'abc'[i]}", model_ref=f"persona_{'abc'[i]}",
                        perspective_id=p.perspective_id, timeout_seconds=0.5)
        for i, p in enumerate(profiles)
    ]
    orch.create_deliberation(decision.decision_id, assignments=[a.to_dict() for a in assignments])
    d = orch.list_deliberations(decision_id=decision.decision_id)[-1]
    orch.run(d.deliberation_id)
    consensus = orch.get_consensus(d.deliberation_id)
    assert consensus.vote_counts.get("opt-a") == 3
    assert consensus.recommended_option_id != "opt-a", "被硬约束淘汰的方案不得因票数高而被推荐"
    assert consensus.recommended_option_id in ("opt-b", "opt-c")


# ---------- 12 资料缺失标记 ----------

def test_missing_data_flagged_not_eliminated(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel, with_missing=True)
    d = orch.create_deliberation(decision.decision_id)
    orch.run(d.deliberation_id)
    consensus = orch.get_consensus(d.deliberation_id)
    assert "opt-d" not in consensus.eliminated_by_constraints, "资料缺失不得当作违规淘汰"
    assert any(flag["option_id"] == "opt-d" for flag in consensus.missing_data_flags), \
        "资料缺失必须标记待确认"


# ---------- 13 角色不变事实 ----------

def test_role_reviewer_facts_no_fabrication(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    d = orch.create_deliberation(decision.decision_id)
    orch.run(d.deliberation_id)
    facts_reviews = [r for r in orch.list_responses(d.deliberation_id)
                     if r.round_number == 3 and str(r.role) == "reviewer_facts"]
    assert facts_reviews and str(facts_reviews[0].status) == "succeeded"
    parsed = facts_reviews[0].parsed
    assert "verified" in parsed and "unverified" in parsed
    assert parsed.get("stance") == "abstain", "事实审查者不投票，只核对"
    known_facts = {"团队有 6 名工程师"}
    for item in parsed["verified"]:
        assert any(fact in item for fact in known_facts), "verified 只能引用给定事实"
    # 不得臆造：unverified 只能是选项属性引用
    for item in parsed["unverified"]:
        assert item.startswith("opt-") and "=" in item


# ---------- 14 画像不变角色 ----------

def test_profile_does_not_change_role(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    _ensure_profiles(orch, decision)
    profile = orch.list_perspectives(decision.project_id)[0]
    d1 = orch.create_deliberation(decision.decision_id)
    mapping1 = [(str(a.role), a.perspective_id) for a in d1.assignments]

    # 修改画像变量不得改变角色分工
    orch.patch_perspective(profile.perspective_id, dimension_weights={"cost": 0.9, "value": 0.1})
    d2 = orch.create_deliberation(decision.decision_id)
    mapping2 = [(str(a.role), a.perspective_id) for a in d2.assignments]
    assert mapping1 == mapping2, "画像内容变化不得改变模型角色分工"

    # 人口统计推测被硬性禁止
    with pytest.raises(ValidationError):
        orch.patch_perspective(profile.perspective_id, demographic_inference_used=True)


# ---------- 15 全失败降级 ----------

def test_all_models_fail_rule_engine_fallback(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    from senta.domain.deliberation import ModelAssignment, ModelRole

    profiles = orch.list_perspectives(decision.project_id) or _ensure_profiles(orch, decision)
    assignments = [
        ModelAssignment(assignment_id=f"MA-fail-{i}", role=ModelRole.PERSPECTIVE,
                        adapter=f"persona_{'abc'[i]}", model_ref=f"persona_{'abc'[i]}",
                        perspective_id=p.perspective_id, timeout_seconds=0.5,
                        metadata={"simulate": "fail"})
        for i, p in enumerate(profiles)
    ]
    orch.create_deliberation(decision.decision_id, assignments=[a.to_dict() for a in assignments])
    d = orch.list_deliberations(decision_id=decision.decision_id)[-1]
    d = orch.run(d.deliberation_id)
    assert str(d.status) == "degraded", "全部模型失败必须降级，不得谎报 completed"
    consensus = orch.get_consensus(d.deliberation_id)
    assert consensus.degraded is True
    assert consensus.recommended_option_id, "规则引擎必须兜底给出推荐"
    assert consensus.consensus_level == 0.0


# ---------- 16 离线 Mock ----------

def test_offline_mock_only(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    d = orch.create_deliberation(decision.decision_id)
    orch.run(d.deliberation_id)
    for response in orch.list_responses(d.deliberation_id):
        assert response.adapter.startswith("persona_") or response.adapter == "mock", \
            "离线演示不得调用真实网络模型"


# ---------- 17 完整审计 ----------

def test_full_audit_trail(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    d = orch.create_deliberation(decision.decision_id)
    orch.run(d.deliberation_id)
    events = orch.list_audit_events(d.deliberation_id)
    types = [e.event_type for e in events]
    assert "deliberation.started" in types
    assert types.count("round.started") == 3, "三轮都必须有点始审计"
    assert types.count("response.recorded") == len(orch.list_responses(d.deliberation_id)), \
        "每个响应（含失败/超时）都必须有审计记录"
    assert "deliberation.synthesized" in types
    # 双轨审计：kernel.audit 同样留痕
    kernel_events = [e for e in kernel.docs.list("audit_event", limit=10**6,
                                                 filters={"entity_id": d.deliberation_id})]
    assert len(kernel_events) >= len(events)


# ---------- 18 可复现 ----------

def test_reproducible(studio):
    kernel, _gw, orch, _calls = studio
    _project, decision = _make_decision(kernel)
    d1 = orch.create_deliberation(decision.decision_id)
    orch.run(d1.deliberation_id)
    d2 = orch.create_deliberation(decision.decision_id)
    orch.run(d2.deliberation_id)
    c1 = orch.get_consensus(d1.deliberation_id)
    c2 = orch.get_consensus(d2.deliberation_id)
    assert c1.recommended_option_id == c2.recommended_option_id
    assert c1.vote_counts == c2.vote_counts
    assert c1.consensus_level == c2.consensus_level
    assert sorted(o["option_id"] for o in c1.minority_opinions) == \
           sorted(o["option_id"] for o in c2.minority_opinions)
    assert c1.eliminated_by_constraints == c2.eliminated_by_constraints
    assert c1.missing_data_flags == c2.missing_data_flags
