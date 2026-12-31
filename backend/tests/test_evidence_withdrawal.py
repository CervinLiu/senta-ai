"""撤回回归：直接调用路由/内存 kernel，不用密钥、模型或外部 API。"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from senta.api.routers.evidence import delete_evidence, get_evidence, patch_evidence, extract_evidence
from senta.context import ContextManager
from senta.context.withdrawal import get_withdrawal
from senta.core.errors import PermissionDeniedError
from senta.domain.context import Fact, Option, Preference
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


@pytest.fixture
def env():
    kernel = SdaKernel({"profile": "test", "api": {}, "storage": {"backend": "memory"}},
                       storage=MemoryStorageAdapter())
    project = kernel.create_project("撤回测试")
    evidence = kernel.register_evidence(project.project_id, "text", b"original quote",
                                        extracted_text="撤回原件事实：预算必须800元")
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(kernel=kernel, config=kernel.config)),
                              state=SimpleNamespace(trace_id="withdrawal-test"), headers={},
                              url=SimpleNamespace(path="/v1/evidence/test"))
    return kernel, project, evidence, request


def _decision(kernel, project_id, source_id, fact_id="F-withdraw"):
    context = kernel.create_decision(project_id, "比较活动方案")
    context = kernel.update_decision_context(context.decision_id, {
        "facts": [Fact(fact_id=fact_id, statement="撤回原件事实：预算必须800元", source_ids=[source_id]),
                  Fact(fact_id="F-keep", statement="独立用户事实", source_ids=["conversation:M-keep"])],
        "preferences": [Preference(preference_id="P", dimension="value", weight=1)],
        "options": [Option(option_id="O1", name="A", attributes={"value": 10}),
                    Option(option_id="O2", name="B", attributes={"value": 20})],
    })
    kernel.set_decision_status(context.decision_id, "confirmed")
    return kernel.get_decision(context.decision_id)


def test_withdrawal_invalidates_business_and_internal_fact_sources_without_rewriting_history(env):
    kernel, project, evidence, request = env
    first = _decision(kernel, project.project_id, evidence.evidence_id)
    second = _decision(kernel, project.project_id, evidence.internal_id)
    unaffected = _decision(kernel, project.project_id, "E-other")
    other_project = kernel.create_project("另一项目")
    other = _decision(kernel, other_project.project_id, evidence.evidence_id)
    result = kernel.evaluate_decision(first.decision_id)
    assert result.recommended_option_id is not None
    old_version = deepcopy(kernel.docs.get_by_business_id("decision_version", f"{first.decision_id}-v2"))
    old_result = deepcopy(kernel.docs.get_by_business_id("decision_result", result.result_id))
    old_analysis = {"internal_id": "analysis-old", "decision_id": first.decision_id,
                    "context_version": first.version, "analysis_summary": "旧资料推荐"}
    kernel.docs.save("client_analysis", "analysis-old", project.project_id, old_analysis)

    response = delete_evidence(request, evidence.evidence_id)["data"]
    assert response["withdrawn"] and response["deleted"] == evidence.evidence_id
    assert not kernel.storage.objects().exists(evidence.raw_ref)
    assert kernel.list_evidence(project.project_id) == []
    for old in (first, second):
        current = kernel.get_decision(old.decision_id)
        assert current.version == old.version + 1
        assert [fact.fact_id for fact in current.facts] == ["F-keep"]
        assert any(unknown.blocking and "已撤回" in unknown.question for unknown in current.unknowns)
        assert kernel.engine.evaluate(current).recommended_option_id is None
        assert evidence.evidence_id not in kernel.engine.evaluate(current).evidence_refs
        assert evidence.internal_id not in kernel.engine.evaluate(current).evidence_refs
    assert kernel.get_decision(unaffected.decision_id).version == unaffected.version
    assert kernel.get_decision(other.decision_id).version == other.version
    assert kernel.get_result(first.decision_id) is None
    # client 按当前 context_version 查询；旧报告仍保留，但不再命中。
    assert not kernel.docs.list("client_analysis", filters={"decision_id": first.decision_id,
                                                          "context_version": first.version + 1})
    assert kernel.docs.get_by_business_id("client_analysis", "analysis-old") == old_analysis
    assert kernel.docs.get_by_business_id("decision_version", f"{first.decision_id}-v2") == old_version
    assert kernel.docs.get_by_business_id("decision_result", result.result_id) == old_result
    assert kernel.list_decision_versions(first.decision_id) == [1, 2, 3]
    tombstone = get_withdrawal(kernel, evidence.evidence_id)
    assert tombstone["evidence_internal_id"] == evidence.internal_id
    assert len(tombstone["affected_decisions"]) == 2
    assert tombstone["history_notice"] and tombstone["raw_delete_status"] == "deleted"
    assert any(event["event_type"] == "decision.evidence_withdrawn" for event in kernel.audit.list(limit=1000))


def test_option_provenance_withdrawal_is_attribute_scoped_or_conservatively_unknown(env):
    kernel, project, evidence, request = env
    context = kernel.create_decision(project.project_id, "来源方案")
    context = kernel.update_decision_context(context.decision_id, {"options": [
        Option(option_id="root", name="整体证据方案", attributes={"cost": 800, "value": 30},
               description="原件说明", provenance={"nested": {"source_ids": [evidence.internal_id]}}),
        Option(option_id="scoped", name="属性证据方案", attributes={"cost": 800, "value": 40},
               provenance={"attributes": {"cost": {"evidence_id": evidence.evidence_id},
                                           "value": {"source_ids": ["E-other"]}}}),
        Option(option_id="keep", name="独立方案", attributes={"cost": 700},
               provenance={"source_ids": [evidence.evidence_id + "0"]}),
    ]})
    old = deepcopy(kernel.docs.get_by_business_id("decision_version", f"{context.decision_id}-v2"))
    delete_evidence(request, evidence.evidence_id)
    current = kernel.get_decision(context.decision_id)
    assert current.version == 3
    root, scoped, keep = current.options
    assert root.attributes == {} and root.description == ""
    assert scoped.attributes == {"value": 40}
    assert keep.attributes == {"cost": 700}  # 不能按 ID 前缀误撤回。
    assert root.provenance["withdrawal"]["status"] == "unknown"
    assert scoped.provenance["candidate_status"] == "pending_confirmation"
    assert any(unknown.blocking for unknown in current.unknowns)
    assert kernel.docs.get_by_business_id("decision_version", f"{context.decision_id}-v2") == old


def test_raw_delete_failure_returns_controlled_error_and_retry_finishes_without_double_version(env, monkeypatch):
    kernel, project, evidence, request = env
    context = _decision(kernel, project.project_id, evidence.evidence_id)
    real_delete = kernel.storage.objects().delete

    def fail(_key):
        raise OSError("storage private credential must not escape")

    monkeypatch.setattr(kernel.storage.objects(), "delete", fail)
    with pytest.raises(HTTPException) as exc:
        delete_evidence(request, evidence.evidence_id)
    assert exc.value.status_code == 503
    assert exc.value.detail["error"]["code"] == "evidence_withdrawal_incomplete"
    assert exc.value.detail["error"]["retryable"] is True
    assert "credential" not in str(exc.value.detail)
    assert kernel.storage.objects().exists(evidence.raw_ref)
    assert kernel.docs.get(evidence.internal_id)  # raw 未删完不能假装 doc 已删除。
    assert get_withdrawal(kernel, evidence.evidence_id)["raw_delete_status"] == "failed"
    assert kernel.get_decision(context.decision_id).version == 3
    assert kernel.list_evidence(project.project_id) == []
    assert not any(event["event_type"] == "evidence.deleted" for event in kernel.audit.list(limit=1000))
    for route, args in ((get_evidence, ()), (patch_evidence, ({"status": "confirmed"},)),
                        (extract_evidence, ())):
        with pytest.raises(HTTPException) as unavailable:
            route(request, evidence.evidence_id, *args)
        assert unavailable.value.status_code == 410
    monkeypatch.setattr(kernel.storage.objects(), "delete", real_delete)
    assert delete_evidence(request, evidence.evidence_id)["data"]["deleted"] == evidence.evidence_id
    assert delete_evidence(request, evidence.evidence_id)["data"]["withdrawn"] is True
    assert kernel.get_decision(context.decision_id).version == 3
    assert get_withdrawal(kernel, evidence.evidence_id)["raw_delete_status"] == "deleted"


def test_silent_delete_noop_is_failure_and_tombstone_still_enforces_tenant(env, monkeypatch):
    kernel, project, evidence, request = env
    real_object_delete = kernel.storage.objects().delete
    real_document_delete = kernel.docs.delete
    monkeypatch.setattr(kernel.storage.objects(), "delete", lambda _key: None)
    with pytest.raises(HTTPException) as exc:
        delete_evidence(request, evidence.evidence_id)
    assert exc.value.status_code == 503
    assert exc.value.detail["error"]["details"]["stage"] == "raw_delete"
    request.headers = {"X-Tenant-Id": "foreign"}
    with pytest.raises(PermissionDeniedError):
        delete_evidence(request, evidence.evidence_id)
    with pytest.raises(PermissionDeniedError):
        get_evidence(request, evidence.evidence_id)
    assert kernel.storage.objects().exists(evidence.raw_ref)
    request.headers = {}
    monkeypatch.setattr(kernel.storage.objects(), "delete", real_object_delete)

    def fail_document_delete(_internal_id):
        raise OSError("document store unavailable")

    monkeypatch.setattr(kernel.docs, "delete", fail_document_delete)
    with pytest.raises(HTTPException) as document_error:
        delete_evidence(request, evidence.evidence_id)
    assert document_error.value.status_code == 503
    assert document_error.value.detail["error"]["details"]["stage"] == "document_delete"
    assert not kernel.storage.objects().exists(evidence.raw_ref)
    assert kernel.docs.get(evidence.internal_id)
    assert get_withdrawal(kernel, evidence.evidence_id)["document_delete_status"] == "failed"
    monkeypatch.setattr(kernel.docs, "delete", real_document_delete)
    assert delete_evidence(request, evidence.evidence_id)["data"]["withdrawn"]


def test_assembly_compression_and_rollback_do_not_restore_withdrawn_current_facts(env):
    kernel, project, evidence, request = env
    conversation = kernel.create_conversation(project.project_id, "旧对话")
    kernel.add_message(conversation.conversation_id, "user", "撤回原件事实：预算必须800元",
                       attachments=[evidence.internal_id])
    kernel.add_message(conversation.conversation_id, "assistant", "旧助手转述：预算必须800元")
    kernel.add_message(conversation.conversation_id, "user", "独立约束：必须白天举办")
    context = _decision(kernel, project.project_id, evidence.evidence_id)
    kernel.evaluate_decision(context.decision_id)
    snapshot = kernel.create_snapshot(project.project_id, "撤回前")
    delete_evidence(request, evidence.evidence_id)
    manager = ContextManager(kernel)
    assembled = manager.assemble(project.project_id, query="预算", decision_id=context.decision_id,
                                 conversation_id=conversation.conversation_id)
    assert "撤回原件事实：预算必须800元" not in assembled.render()
    assert "旧助手转述" not in assembled.render()
    assert "独立用户事实" in assembled.render()
    assert "资料撤回声明" in assembled.sections
    assert "旧推荐不代表当前结论" in assembled.sections["历史决策摘要"]
    assert assembled.manifest["withdrawn_evidence_ids"] == [evidence.evidence_id]
    assert not assembled.manifest["sources"]
    summary = manager.compress_conversation(conversation.conversation_id)["summary"]
    assert "撤回原件事实" not in summary and "【撤回声明】" in summary
    assert any("撤回原件事实" in message.content for message in manager.expand_conversation(conversation.conversation_id))
    kernel.restore_snapshot(snapshot["snapshot_id"])
    assert kernel.get_decision(context.decision_id).version == 3
    assert kernel.get_result(context.decision_id) is None
    assert "撤回原件事实" not in manager.assemble(project.project_id).render()
    restored = manager.rollback_decision(context.decision_id, 2)
    assert restored.version == 4
    assert [fact.fact_id for fact in restored.facts] == ["F-keep"]
    assert any(unknown.blocking for unknown in restored.unknowns)
    # 直接重新提交历史 facts，也不能绕过当前读/写保护。
    historical = kernel.docs.get_by_business_id("decision_version", f"{context.decision_id}-v2")
    assert historical["facts"][0]["source_ids"] == [evidence.evidence_id]
    updated = kernel.update_decision_context(context.decision_id, {
        "facts": [Fact.model_validate(fact) for fact in historical["facts"]]})
    assert [fact.fact_id for fact in updated.facts] == ["F-keep"]
    assert kernel.evaluate_decision(context.decision_id).recommended_option_id is None
