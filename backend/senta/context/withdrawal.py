"""证据撤回：独立 tombstone，当前背景失效，历史文档保持不可变。"""
from __future__ import annotations

import re

from senta.core.errors import NotFoundError
from senta.domain.context import DecisionContext, Unknown


class WithdrawalFailure(Exception):
    def __init__(self, evidence_id: str, stage: str) -> None:
        super().__init__("资料已撤回，但删除尚未完成，请重试")
        self.evidence_id = evidence_id
        self.stage = stage


def get_withdrawal(kernel, evidence_id: str) -> dict | None:
    try:
        return kernel.docs.get_by_business_id("evidence_withdrawal", evidence_id)
    except NotFoundError:
        return None


def list_withdrawals(kernel, project_id: str) -> list[dict]:
    return kernel.docs.list("evidence_withdrawal", project_id=project_id, limit=10**6)


def source_ids(withdrawals: list[dict]) -> set[str]:
    return {value for row in withdrawals
            for value in (row["evidence_id"], row["evidence_internal_id"])}


def references(value, ids: set[str]) -> bool:
    """支持嵌套 provenance 和 evidence:ID / ID#区域；不误匹配 ID 前缀。"""
    if isinstance(value, str):
        return bool(ids.intersection(re.findall(r"[\w-]+", value)))
    if isinstance(value, dict):
        return any(references(item, ids) for key, item in value.items()
                   if key != "withdrawal")
    if isinstance(value, (list, tuple)):
        return any(references(item, ids) for item in value)
    return False


def _prune(value, ids: set[str]):
    if isinstance(value, dict):
        return {key: _prune(item, ids) for key, item in value.items()
                if not (isinstance(item, str) and references(item, ids))}
    if isinstance(value, list):
        return [_prune(item, ids) for item in value
                if not (isinstance(item, str) and references(item, ids))]
    return value


def withdrawal_changes(context: DecisionContext, withdrawals: list[dict]) -> tuple[dict, dict]:
    """只删除当前来源依赖；不会改写 decision_version/result/client_analysis。"""
    ids = source_ids(withdrawals)
    removed_facts = [fact for fact in context.facts if ids.intersection(fact.source_ids)]
    facts = [fact for fact in context.facts if not ids.intersection(fact.source_ids)]
    options = []
    removed_attributes: dict[str, list[str]] = {}
    affected_ids = {sid for fact in removed_facts for sid in fact.source_ids if sid in ids}
    for original in context.options:
        if not references(original.provenance, ids):
            options.append(original)
            continue
        option = original.model_copy(deep=True)
        affected_ids.update(sid for sid in ids if references(option.provenance, {sid}))
        # 有属性级来源时仅剔除相应属性；整体来源命中或无法定位时保守清空属性。
        attribute_sources = option.provenance.get("attributes", {})
        other_sources = {key: value for key, value in option.provenance.items()
                         if key not in {"attributes", "withdrawal"}}
        if (isinstance(attribute_sources, dict) and not references(other_sources, ids)
                and any(key in option.attributes and references(value, ids)
                        for key, value in attribute_sources.items())):
            keys = [key for key in option.attributes if references(attribute_sources.get(key), ids)]
        else:
            keys = list(option.attributes)
            option.description = ""
        for key in keys:
            option.attributes.pop(key, None)
        removed_attributes[option.option_id] = keys
        option.provenance = _prune(option.provenance, ids)
        option.provenance["candidate_status"] = "pending_confirmation"
        option.provenance["withdrawal"] = {
            "evidence_ids": [row["evidence_id"] for row in withdrawals
                             if {row["evidence_id"], row["evidence_internal_id"]}.intersection(affected_ids)],
            "removed_attributes": keys,
            "status": "unknown",
        }
        options.append(option)

    unknowns = list(context.unknowns)
    changed_unknowns = False
    for row in withdrawals:
        if not {row["evidence_id"], row["evidence_internal_id"]}.intersection(affected_ids):
            continue
        unknown_id = f"withdrawal:{row['evidence_id']}"
        existing = next((unknown for unknown in unknowns if unknown.unknown_id == unknown_id), None)
        if existing is None:
            unknowns.append(Unknown(
                unknown_id=unknown_id,
                question=f"资料 {row['evidence_id']} 已撤回，相关事实/方案属性需重新核对并确认。",
                impact="原件不再是当前事实依据；核对前阻断最终推荐。", blocking=True,
            ))
            changed_unknowns = True
        elif not existing.blocking:
            # 来源仍失效时不能通过把阻断标记改为 false 绕过确认门。
            unknowns[unknowns.index(existing)] = existing.model_copy(update={"blocking": True})
            changed_unknowns = True
    changes = {}
    if removed_facts:
        changes["facts"] = facts
    if removed_attributes:
        changes["options"] = options
    if changed_unknowns:
        changes["unknowns"] = unknowns
    return changes, {"fact_ids": [fact.fact_id for fact in removed_facts],
                     "option_attributes": removed_attributes}


def current_context(kernel, context: DecisionContext) -> DecisionContext:
    """读/写安全网：回滚或重新提交旧事实不能恢复已撤回来源。"""
    withdrawals = list_withdrawals(kernel, context.project_id)
    changes, _ = withdrawal_changes(context, withdrawals)
    for key, value in changes.items():
        setattr(context, key, value)
    # 快照可带回旧 version；有效当前版本不得落回撤回前，否则旧分析会再次命中。
    floors = [impact["version_after"] for row in withdrawals
              for impact in row.get("affected_decisions", [])
              if impact["decision_id"] == context.decision_id]
    context.version = max([context.version, *floors])
    return context


def withdraw_evidence(kernel, evidence_id: str, actor: str = "user") -> dict:
    tombstone = get_withdrawal(kernel, evidence_id)
    if tombstone is None:
        evidence = kernel.get_evidence(evidence_id)
        tombstone = {
            "internal_id": f"withdrawal:{evidence_id}", "evidence_id": evidence_id,
            "evidence_internal_id": evidence.internal_id, "project_id": evidence.project_id,
            "raw_ref": evidence.raw_ref, "content_sha256": evidence.content_sha256,
            "created_at": kernel._now_iso(), "withdrawn_at": kernel._now_iso(),
            "actor": actor, "status": "withdrawn", "raw_delete_status": "pending",
            "document_delete_status": "pending", "affected_decisions": [],
            "history_notice": "原始资料已撤回；旧版本/旧结果仅为历史记录，不得用作当前事实依据。",
        }
        # 必须先保存撤回声明，再执行任何不可逆删除；异常时仍 fail-closed。
        kernel.docs.save("evidence_withdrawal", evidence_id, evidence.project_id, tombstone)
        kernel.audit.record("evidence.withdrawal_requested", actor=actor,
                            project_id=evidence.project_id, entity_id=evidence_id,
                            payload={"evidence_internal_id": evidence.internal_id,
                                     "history_notice": tombstone["history_notice"]})

    project_id = tombstone["project_id"]
    stage = "context_invalidation"
    try:
        # 使用持久化原文档查依赖，不能先走已过滤的 get/list_decision。
        rows = kernel.docs.list("decision_context", project_id=project_id, limit=10**6)
        for row in rows:
            context = DecisionContext.model_validate(row)
            changes, detail = withdrawal_changes(context, [tombstone])
            if not changes:
                continue
            before_version = context.version
            updated = kernel.update_decision_context(context.decision_id, changes,
                                                     actor="system:evidence_withdrawal")
            impact = {"decision_id": context.decision_id, "version_before": before_version,
                      "version_after": updated.version, **detail}
            tombstone["affected_decisions"].append(impact)
            kernel.docs.save("evidence_withdrawal", evidence_id, project_id, tombstone)
            kernel.audit.record("decision.evidence_withdrawn", actor=actor,
                                project_id=project_id, entity_id=context.decision_id,
                                payload={"evidence_id": evidence_id, **impact,
                                         "history_notice": tombstone["history_notice"]})

        stage = "raw_delete"
        objects = kernel.storage.objects()
        objects.delete(tombstone["raw_ref"])
        # 检查静默 no-op/假成功，原件真实存在时绝不能返回 deleted。
        if objects.exists(tombstone["raw_ref"]):
            raise RuntimeError("raw object remains after delete")
        tombstone["raw_delete_status"] = "deleted"
        kernel.docs.save("evidence_withdrawal", evidence_id, project_id, tombstone)
        stage = "document_delete"
        try:
            kernel.docs.get(tombstone["evidence_internal_id"])
        except NotFoundError:
            pass  # 已成功删除后的幂等重试。
        else:
            kernel.docs.delete(tombstone["evidence_internal_id"])
            try:
                kernel.docs.get(tombstone["evidence_internal_id"])
            except NotFoundError:
                pass
            else:
                raise RuntimeError("evidence document remains after delete")
        tombstone["document_delete_status"] = "deleted"
        tombstone["completed_at"] = kernel._now_iso()
        tombstone.pop("failed_stage", None)
        tombstone.pop("error_type", None)
        kernel.docs.save("evidence_withdrawal", evidence_id, project_id, tombstone)
        kernel.audit.record("evidence.deleted", actor=actor, project_id=project_id,
                            entity_id=evidence_id, payload={"withdrawn": True,
                            "affected_decisions": tombstone["affected_decisions"],
                            "history_notice": tombstone["history_notice"]})
    except Exception as exc:
        tombstone["failed_stage"] = stage
        tombstone["error_type"] = type(exc).__name__  # 不将存储错误内容/路径/凭据暴露给客户端。
        if stage == "raw_delete":
            tombstone["raw_delete_status"] = "failed"
        elif stage == "document_delete":
            tombstone["document_delete_status"] = "failed"
        kernel.docs.save("evidence_withdrawal", evidence_id, project_id, tombstone)
        kernel.audit.record("evidence.withdrawal_failed", actor=actor, project_id=project_id,
                            entity_id=evidence_id, payload={"stage": stage,
                            "error_type": type(exc).__name__, "withdrawn": True})
        raise WithdrawalFailure(evidence_id, stage) from exc
    return {"deleted": evidence_id, "withdrawn": True,
            "affected_decisions": tombstone["affected_decisions"],
            "history_notice": tombstone["history_notice"]}
