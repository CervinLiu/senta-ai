"""内核生命周期测试：项目→会话→消息→决策→证据→计划→审批→执行→快照→删除。"""

from __future__ import annotations

import pytest

from senta.core.errors import HighRiskBlockedError, NotFoundError, PermissionDeniedError
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


@pytest.fixture
def kernel() -> SdaKernel:
    config = {
        "profile": "test",
        "storage": {"backend": "memory"},
        "decision": {"hard_constraint_action": "eliminate"},
        "api": {},
        "logging": {},
        "governance": {},
    }
    return SdaKernel(config=config, storage=MemoryStorageAdapter())


def test_project_lifecycle(kernel):
    project = kernel.create_project("测试项目", "描述")
    assert project.project_id.startswith("P-")
    assert kernel.get_project(project.project_id).name == "测试项目"
    kernel.patch_project(project.project_id, description="新描述")
    assert kernel.get_project(project.project_id).description == "新描述"


def test_conversation_and_messages(kernel):
    project = kernel.create_project("聊天项目")
    conversation = kernel.create_conversation(project.project_id, "首次沟通")
    kernel.add_message(conversation.conversation_id, "user", "我想在三个方案里选一个")
    kernel.add_message(conversation.conversation_id, "assistant", "好的，先了解一下你的目标")
    messages = kernel.list_messages(conversation.conversation_id)
    assert len(messages) == 2
    assert str(messages[0].role) == "user"


def test_decision_versioning(kernel, sample_context):
    project = kernel.create_project("决策项目")
    decision = kernel.create_decision(project.project_id, sample_context.problem)
    assert decision.decision_id.startswith("D-")
    decision.goals = sample_context.goals
    decision.preferences = sample_context.preferences
    decision.constraints = sample_context.constraints
    decision.options = sample_context.options
    decision.unknowns = sample_context.unknowns
    kernel.update_decision_context(decision.decision_id, {"options": sample_context.options})
    reloaded = kernel.get_decision(decision.decision_id)
    assert reloaded.version == 2
    assert reloaded.version_log[-1]["version"] == 2


def test_evaluate_and_self_decide_persist(kernel, sample_context):
    project = kernel.create_project("评估项目")
    decision = kernel.create_decision(project.project_id, sample_context.problem)
    kernel.update_decision_context(
        decision.decision_id,
        {"options": sample_context.options, "preferences": sample_context.preferences,
         "constraints": sample_context.constraints, "unknowns": sample_context.unknowns},
    )
    result = kernel.evaluate_decision(decision.decision_id)
    assert result.recommended_option_id == "O1"
    assert kernel.get_result(decision.decision_id).recommended_option_id == "O1"
    branches, recommended, reasons, divergences = kernel.self_decide(decision.decision_id)
    assert len(branches) == 6
    assert recommended == "O1"


def test_current_result_is_limited_to_current_context_version(kernel, sample_context):
    """上下文更新后不得将旧结果误报为当前结论，重评估保留真实旧基线。"""
    project = kernel.create_project("结果版本项目")
    decision = kernel.create_decision(project.project_id, sample_context.problem)
    current = kernel.update_decision_context(
        decision.decision_id,
        {"options": sample_context.options, "preferences": sample_context.preferences},
    )
    first = kernel.evaluate_decision(decision.decision_id)
    assert first.result_id.startswith(f"{decision.decision_id}-v{current.version}-")
    assert first.result_id.endswith(first.reproducible_hash[:16])
    assert kernel.get_result(decision.decision_id).result_id == first.result_id

    updated = kernel.update_decision_context(decision.decision_id, {"problem": "更新后的问题"})
    assert kernel.get_result(decision.decision_id) is None
    second = kernel.evaluate_decision(decision.decision_id)
    assert second.result_id.startswith(f"{decision.decision_id}-v{updated.version}-")
    assert second.baseline_recommended_option_id == first.recommended_option_id
    assert kernel.get_result(decision.decision_id).result_id == second.result_id


def test_evidence_register_and_dedup(kernel):
    project = kernel.create_project("证据项目")
    e1 = kernel.register_evidence(project.project_id, "text", b"\xe5\x90\x8c\xe4\xb8\x80\xe5\x86\x85\xe5\xae\xb9", title="报价单")
    e2 = kernel.register_evidence(project.project_id, "text", b"\xe5\x90\x8c\xe4\xb8\x80\xe5\x86\x85\xe5\xae\xb9", title="报价单")
    assert e1.content_sha256 == e2.content_sha256
    assert e2.dedup_group is not None
    raw = kernel.storage.objects().get(e1.raw_ref)
    assert raw == b"\xe5\x90\x8c\xe4\xb8\x80\xe5\x86\x85\xe5\xae\xb9"


def test_evidence_conflict_detection(kernel):
    project = kernel.create_project("冲突项目")
    kernel.register_evidence(project.project_id, "text", b"budget-10000", title="预算", extracted_text="预算一万元")
    kernel.register_evidence(project.project_id, "text", b"budget-20000", title="预算", extracted_text="预算两万元")
    conflicts = kernel.detect_evidence_conflicts(project.project_id)
    assert len(conflicts) == 1
    assert conflicts[0]["topic"] == "预算"


def test_plan_approval_and_execution(kernel, sample_context):
    project = kernel.create_project("执行项目")
    decision = kernel.create_decision(project.project_id, sample_context.problem)
    plan = kernel.create_plan(
        decision.decision_id, "落地计划",
        tasks=[
            {"title": "确认场地", "owner_kind": "human", "risk_level": "low"},
            {"title": "发送通知邮件", "owner_kind": "connector", "risk_level": "high", "approval_required": True},
        ],
        stop_conditions=["预算超限即停"],
    )
    assert len(plan.tasks) == 2

    # 低风险人类任务可直接执行（模拟执行器）
    receipt = kernel.execute_task(plan.plan_id, "T01", executor=lambda payload: {"done": True}, approved=True)
    assert str(receipt.status) == "succeeded"

    # 高风险任务未经审批 → 阻断
    with pytest.raises((PermissionDeniedError, HighRiskBlockedError)):
        kernel.execute_task(plan.plan_id, "T02", executor=lambda payload: {"sent": True}, approved=False)

    # 人工审批后放行
    approval = kernel.request_approval(plan.plan_id, "T02", "发送前需确认")
    kernel.decide_approval(approval.approval_id, True, decided_by="user:test")
    receipt2 = kernel.execute_task(plan.plan_id, "T02", executor=lambda payload: {"sent": True}, approved=True)
    assert str(receipt2.status) == "succeeded"


def test_competition_profile_blocks_external_execution(kernel, sample_context):
    project = kernel.create_project("比赛项目")
    decision = kernel.create_decision(project.project_id, sample_context.problem)
    plan = kernel.create_plan(decision.decision_id, "比赛计划",
                              tasks=[{"title": "硬件输出", "owner_kind": "connector", "risk_level": "low"}])
    with pytest.raises(HighRiskBlockedError):
        kernel.execute_task(
            plan.plan_id, "T01", executor=lambda payload: {},
            approved=True, external_execution_allowed=False,
        )


def test_snapshot_restore(kernel, sample_context):
    project = kernel.create_project("快照项目")
    decision = kernel.create_decision(project.project_id, sample_context.problem)
    kernel.update_decision_context(decision.decision_id, {"options": sample_context.options})
    snapshot = kernel.create_snapshot(project.project_id, "v1")
    kernel.update_decision_context(decision.decision_id, {"problem": "改过的问题"})
    kernel.restore_snapshot(snapshot["snapshot_id"])
    restored = kernel.get_decision(decision.decision_id)
    assert restored.problem == sample_context.problem


def test_delete_project_removes_entities(kernel):
    project = kernel.create_project("删除项目")
    decision = kernel.create_decision(project.project_id, "问题")
    kernel.delete_project(project.project_id)
    with pytest.raises(NotFoundError):
        kernel.get_decision(decision.decision_id)
    # 审计保留
    events = kernel.audit.list(project_id=project.project_id)
    assert any(e["event_type"] == "project.deleted" for e in events)
