"""2026-11-08 修正单（第一批）反例回归。

每条用例对应审核报告里的一个真实反例：修前会失败，修后必须通过。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.automation import AutomationScheduler
from senta.core.config import load_config
from senta.core.errors import ValidationError
from senta.decision.chain import DecisionEngine
from senta.decision.rollout import three_scenarios
from senta.decision.scenarios import run_scenario
from senta.deliberation.prompts import validate_response
from senta.deliberation.synthesis import synthesize_consensus
from senta.domain.context import (
    Constraint,
    ConstraintKind,
    DecisionContext,
    Option,
    Preference,
    Unknown,
)
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


def _budget_context(threshold, *, extra_option=None) -> DecisionContext:
    options = [
        Option(option_id="A", name="方案A", attributes={"cost": 120, "benefit": 100}),
        Option(option_id="B", name="方案B", attributes={"cost": 80, "benefit": 20}),
    ]
    if extra_option is not None:
        options.append(extra_option)
    return DecisionContext(
        decision_id="D-FIX-0001",
        project_id="P-FIX-0001",
        problem="预算内选方案",
        preferences=[Preference(preference_id="P1", dimension="benefit", weight=1.0, direction="max")],
        constraints=[
            Constraint(
                constraint_id="C1",
                kind=ConstraintKind.HARD,
                statement="预算不能超过100",
                check={"attribute": "cost", "op": "<=", "value": threshold},
            )
        ],
        options=options,
    )


def test_string_threshold_does_not_recommend_over_budget_option():
    """页面把阈值传成字符串 "100" 时，仍必须淘汰成本 120 的方案 A。"""
    engine = DecisionEngine()
    numeric = engine.evaluate(_budget_context(100))
    textual = engine.evaluate(_budget_context("100"))

    assert numeric.recommended_option_id == "B"
    assert textual.recommended_option_id == "B"
    eliminated = {row.option_id for row in textual.score_rows if row.eliminated}
    assert eliminated == {"A"}
    assert textual.baseline_recommended_option_id == "B"


def test_equals_alias_is_normalized_not_treated_as_unknown_operator():
    context = _budget_context("80")
    context.constraints[0].check = {"attribute": "cost", "op": "=", "value": "80"}
    result = DecisionEngine().evaluate(context)
    assert result.recommended_option_id == "B"
    assert {row.option_id for row in result.score_rows if row.eliminated} == {"A"}


def test_option_missing_attribute_is_not_presented_as_feasible():
    """缺硬限制属性的方案只能待确认，不能作为正式推荐。"""
    context = _budget_context(100, extra_option=Option(option_id="C", name="方案C", attributes={"benefit": 999}))
    result = DecisionEngine().evaluate(context)
    # C 分最高但缺 cost，不能推荐
    assert result.recommended_option_id in {"B", None}
    assert result.recommended_option_id != "C"
    assert any("需用户确认" in item for item in result.pending_confirmations)


def test_no_verified_candidate_yields_no_formal_recommendation():
    context = _budget_context(50)  # A、B 都超预算
    result = DecisionEngine().evaluate(context)
    assert result.recommended_option_id is None
    assert any("无可行方案" in reason for reason in result.reasons)


def test_constraint_without_machine_check_is_not_counted_as_passed():
    context = _budget_context(100)
    context.constraints[0].check = None
    result = DecisionEngine().evaluate(context)
    assert result.recommended_option_id is None
    assert any("硬限制机检" in reason for reason in result.reasons)


def test_adverse_scenario_really_raises_cost_and_eliminates():
    """困难情景 +30% 必须真的写进属性；成本 95 涨到 123.5 后超预算被淘汰。"""
    context = DecisionContext(
        decision_id="D-FIX-0002",
        project_id="P-FIX-0002",
        problem="预算 100",
        preferences=[Preference(preference_id="P1", dimension="benefit", weight=1.0, direction="max")],
        constraints=[Constraint(constraint_id="C1", kind=ConstraintKind.HARD,
                                statement="预算不能超过100",
                                check={"attribute": "cost", "op": "<=", "value": 100})],
        options=[
            Option(option_id="A", name="方案A", attributes={"cost": 95, "benefit": 90}),
            Option(option_id="B", name="方案B", attributes={"cost": 60, "benefit": 40}),
        ],
    )
    engine = DecisionEngine()
    baseline = engine.evaluate(context)
    assert baseline.recommended_option_id == "A"

    scenarios = three_scenarios(context)
    adverse = next(s for s in scenarios if s.kind == "adverse")
    assert adverse.recommended_option_id == "B"
    assert {row.option_id for row in adverse.score_rows if row.eliminated} == {"A"}

    # 与手工输入同样的 30% 涨幅结果一致
    manual = run_scenario(context, "manual", "手工困难", {"option_attributes": {"A": {"cost": 123.5}}})
    assert manual.recommended_option_id == adverse.recommended_option_id


def test_automation_rejects_target_in_another_project():
    kernel = SdaKernel(config={"profile": "test", "storage": {"backend": "memory"}, "api": {}},
                       storage=MemoryStorageAdapter())
    project_a = kernel.create_project("A 的项目", tenant_id="tenant-a")
    project_b = kernel.create_project("B 的项目", tenant_id="tenant-b")
    decision_b = kernel.create_decision(project_b.project_id, "B 的决策")
    plan_b = kernel.create_plan(decision_b.decision_id, "B 计划", [{"title": "只读核对", "risk_level": "low"}])
    scheduler = AutomationScheduler(kernel)

    with pytest.raises(ValidationError) as excinfo:
        scheduler.create(project_a.project_id, "越权暂停", "schedule", {"interval_seconds": 60},
                         {"kind": "pause_plan", "plan_id": plan_b.plan_id})
    assert excinfo.value.details.get("reason") == "foreign_target"
    assert str(kernel.get_plan(plan_b.plan_id).status) != "paused"

    # 直接读取仍被租户隔离挡住（对照：归属检查本身有效）
    assert kernel.get_plan(plan_b.plan_id).project_id == project_b.project_id


def test_automation_tick_revalidates_target_after_record_tampering():
    """旧记录/后续目标变化不能绕过创建检查：tick 时重新核验。"""
    kernel = SdaKernel(config={"profile": "test", "storage": {"backend": "memory"}, "api": {}},
                       storage=MemoryStorageAdapter())
    project_a = kernel.create_project("A 的项目", tenant_id="tenant-a")
    project_b = kernel.create_project("B 的项目", tenant_id="tenant-b")
    decision_a = kernel.create_decision(project_a.project_id, "A 的决策")
    plan_a = kernel.create_plan(decision_a.decision_id, "A 计划", [{"title": "只读核对", "risk_level": "low"}])
    decision_b = kernel.create_decision(project_b.project_id, "B 的决策")
    plan_b = kernel.create_plan(decision_b.decision_id, "B 计划", [{"title": "只读核对", "risk_level": "low"}])
    scheduler = AutomationScheduler(kernel)
    automation = scheduler.create(project_a.project_id, "暂停自己的计划", "schedule",
                                  {"interval_seconds": 60},
                                  {"kind": "pause_plan", "plan_id": plan_a.plan_id})
    # 模拟旧记录被改成指向他人计划（例如历史遗留数据）
    document = kernel.docs.get_by_business_id("automation", automation.automation_id)
    document["action"] = {"kind": "pause_plan", "plan_id": plan_b.plan_id}
    kernel.docs.save("automation", automation.automation_id, project_a.project_id, document)

    run = scheduler.tick()[0]
    assert run.outcome == "failed"
    assert run.detail.get("reason") == "target_ownership"
    assert str(kernel.get_plan(plan_b.plan_id).status) != "paused"


@pytest.fixture
def client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


def test_rejected_understanding_blocks_every_recommendation_entry(client):
    auth = {"X-API-Key": "test-key"}
    project = client.post("/v1/projects", json={"name": "拒绝理解"}, headers=auth).json()["data"]
    decision = client.post(
        f"/v1/projects/{project['project_id']}/decisions",
        json={"problem": "要不要换供应商", "options": [{"option_id": "A", "name": "换"},
                                                     {"option_id": "B", "name": "不换"}]},
        headers=auth,
    ).json()["data"]

    rejected = client.post(f"/v1/decisions/{decision['decision_id']}/approve",
                           json={"approved": False}, headers=auth)
    assert rejected.status_code == 200
    status = client.get(f"/v1/decisions/{decision['decision_id']}", headers=auth).json()["data"]["context"]["status"]
    assert status == "rejected"

    for path in ("evaluate", "self-decide", "simulate"):
        response = client.post(f"/v1/decisions/{decision['decision_id']}/{path}", json={}, headers=auth)
        assert response.status_code >= 400, path
        assert "拒绝" in response.text

    # 主动结构化编辑 = 重新表达，允许回到 draft 重新走确认
    reopened = client.patch(f"/v1/decisions/{decision['decision_id']}/context",
                            json={"problem": "要不要换供应商（已修正）"}, headers=auth)
    assert reopened.status_code == 200
    assert reopened.json()["data"]["status"] == "draft"


def _snapshot(options):
    return DecisionContext(
        decision_id="D-SYN-0001", project_id="P-SYN-0001", problem="投票",
        preferences=[Preference(preference_id="P1", dimension="value", weight=1.0)],
        options=options,
    ).model_dump(mode="json")


def _vote(option_id, perspective="x"):
    return {"status": "succeeded", "round_number": 1, "role": "perspective",
            "perspective_id": perspective, "parsed": {"stance": "support", "reasoning": ["r"],
                                                      "top_option_id": option_id}}


def test_synthesis_ignores_votes_for_nonexistent_option():
    options = [Option(option_id="A", name="A", attributes={"value": 10}),
               Option(option_id="B", name="B", attributes={"value": 30})]
    result = synthesize_consensus(
        deliberation_id="DEL-1", decision_id="D-SYN-0001",
        context_snapshot=_snapshot(options),
        responses=[_vote("Z", "p1"), _vote("Z", "p2"), _vote("B", "p3")],
        perspectives={},
    )
    assert result["consensus"]["recommended_option_id"] == "B"
    assert any(c["kind"] == "vote_vs_invalid_option" for c in result["conflicts"])
    assert "Z" not in result["consensus"]["vote_counts"]


def test_synthesis_does_not_pick_another_option_when_blocking_unknown():
    options = [Option(option_id="A", name="A", attributes={"value": 10}),
               Option(option_id="B", name="B", attributes={"value": 30})]
    snapshot = _snapshot(options)
    snapshot["unknowns"] = [Unknown(unknown_id="U1", question="预算到底多少", blocking=True).model_dump(mode="json")]
    result = synthesize_consensus(
        deliberation_id="DEL-2", decision_id="D-SYN-0001",
        context_snapshot=snapshot,
        responses=[_vote("A", "p1"), _vote("A", "p2")],
        perspectives={},
    )
    assert result["consensus"]["recommended_option_id"] is None
    assert any(c["kind"] == "blocking_unknown" for c in result["conflicts"])


def test_bad_deliberation_payload_is_rejected_locally():
    assert validate_response({}) != []
    assert validate_response({"stance": "maybe", "reasoning": ["x"]}) != []
    assert validate_response({"stance": "support", "reasoning": []}) != []
    assert validate_response({"stance": "support", "reasoning": ["x"], "top_option_id": 3}) != []
    assert validate_response({"stance": "support", "reasoning": ["x"], "top_option_id": "A"}) == []
