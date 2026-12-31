"""SDA 内核：项目/会话/消息/决策/证据/计划的生命周期编排。

对外（API、CLI、未来的 App/Senta.im）只调用本层；不直接触碰存储与引擎细节。
"""

from __future__ import annotations

from senta.core.errors import ConflictError, HighRiskBlockedError, NotFoundError
from senta.core.ids import new_decision_id, new_evidence_id, new_execution_id
from senta.decision.chain import DecisionEngine
from senta.decision.labels import CHAIN_STAGES, ReadableLabels, advance, chain_status
from senta.domain.context import DecisionContext, DecisionContextStatus, Option
from senta.domain.entity_kinds import (
    RETAINED_AUDIT_KINDS,
    RETAINED_RECOVERY_KINDS,
    USER_DATA_KINDS,
)
from senta.domain.conversation import Conversation, Message, MessageRole, ResponseChannel
from senta.domain.decision_result import BranchStrategy, DecisionBranch, DecisionResult, Scenario
from senta.domain.evidence import EvidenceObject, EvidenceKind, EvidenceRegion, EvidenceStatus
from senta.domain.execution import (
    REVOCABLE_TASK_STATUSES,
    Approval,
    ApprovalStatus,
    ExecutionPlan,
    ExecutionReceipt,
    PlanTask,
    ReceiptStatus,
    Retrospect,
    TaskStatus,
)
from senta.domain.project import Project, ProjectStatus
from senta.governance.audit import AuditLog
from senta.storage.base import StorageAdapter
from senta.storage.factory import create_storage


class SdaKernel:
    def __init__(
        self,
        config: dict,
        storage: StorageAdapter | None = None,
        engine: DecisionEngine | None = None,
    ) -> None:
        self.config = config
        self.storage = storage or create_storage(config)
        self.docs = self.storage.docs()
        self.audit = AuditLog(self.docs)
        self.engine = engine or DecisionEngine(
            hard_constraint_action=config.get("decision", {}).get(
                "hard_constraint_action", "eliminate"
            )
        )
        # N05.1：可读编号分配（KV 持久化，跨重启不重号）
        self.labels = ReadableLabels(self.storage.kv())

    # ================= 项目 =================

    def create_project(
        self,
        name: str,
        description: str = "",
        tenant_id: str = "default",
        tags: list[str] | None = None,
    ) -> Project:
        project = Project(name=name, description=description, tenant_id=tenant_id, tags=tags or [])
        self._save_project(project)
        self.audit.record(
            "project.created", project_id=project.project_id, entity_type="project",
            entity_id=project.project_id, payload={"name": name},
        )
        return project

    def get_project(self, project_id: str) -> Project:
        return self._load_project(project_id)

    def list_projects(self, limit: int = 100, tenant_id: str | None = None) -> list[Project]:
        projects = [
            Project.model_validate(d)
            for d in self.docs.list("project", limit=limit)
            if d.get("status") != ProjectStatus.DELETED.value
        ]
        if tenant_id is not None:
            projects = [p for p in projects if p.tenant_id == tenant_id]
        return projects

    def patch_project(self, project_id: str, **fields) -> Project:
        project = self._load_project(project_id)
        for key, value in fields.items():
            if hasattr(project, key):
                setattr(project, key, value)
        project.touch()
        self._save_project(project)
        self.audit.record("project.patched", project_id=project_id, entity_id=project_id,
                          payload={"fields": sorted(fields)})
        return project

    def purge_project_data(self, project_id: str, include_raw: bool = True) -> dict:
        """清除项目下全部用户正文与派生数据，返回按 kind 的删除统计。

        单一事实来源：删除清单取自 :mod:`senta.domain.entity_kinds`，与
        ``DataManager.delete_user_data`` 共用，避免两处名单漂移导致审议
        正文（perspective_response 等）在删除项目后残留。

        ``RETAINED_AUDIT_KINDS`` 中的审计留痕**按策略保留**：它们只承载
        事件类型、轮次、状态、模型引用等元数据，不含决策正文，用于合规与
        追溯；确需清除应走独立合规流程，而不是在项目删除里静默抹掉。
        """
        removed: dict[str, int] = {}
        for kind in USER_DATA_KINDS:
            while True:
                batch = self.docs.list(kind, project_id=project_id, limit=1000)
                if not batch:
                    break
                deleted = 0
                for doc in batch:
                    if kind == "evidence" and include_raw:
                        raw_ref = doc.get("raw_ref")
                        if raw_ref and self.storage.objects().exists(raw_ref):
                            self.storage.objects().delete(raw_ref)
                    # 与 StorageAdapter._doc_internal_id 的取值顺序严格一致：
                    # 只有这些键会成为 entities.internal_id，用其它业务键删除会落空。
                    internal_id = (
                        doc.get("internal_id") or doc.get("event_id")
                        or doc.get("snapshot_id") or doc.get("backup_id")
                        or doc.get("index_id")
                    )
                    if internal_id:
                        self.docs.delete(internal_id)
                        deleted += 1
                removed[kind] = removed.get(kind, 0) + deleted
                if not deleted:
                    break
        return {
            "removed": removed,
            "total": sum(removed.values()),
            "retained_audit_kinds": list(RETAINED_AUDIT_KINDS),
            "retained_recovery_kinds": list(RETAINED_RECOVERY_KINDS),
        }

    def delete_project(self, project_id: str) -> None:
        """删除项目及其全部用户正文/派生数据；审计留痕按策略保留。

        项目名与描述属于正文（客户常把问题写进描述），删除时一并脱敏，
        否则"已删数据"里还留着问题原文。
        """
        project = self._load_project(project_id)
        project.name = "[已删除]"
        project.description = ""
        project.tags = []
        project.status = ProjectStatus.DELETED
        self._save_project(project)
        self.purge_project_data(project_id)
        self.audit.record("project.deleted", project_id=project_id,
                          entity_id=project_id, payload={})

    def _save_project(self, project: Project) -> None:
        self.docs.save("project", project.project_id, project.project_id, project.to_dict())

    def _load_project(self, project_id: str) -> Project:
        try:
            project = Project.model_validate(self.docs.get_by_business_id("project", project_id))
        except NotFoundError:
            raise NotFoundError(
                f"实体不存在: project/{project_id}",
                details={"project_id": project_id},
                message_key="error.not_found",
            ) from None
        if project.status == ProjectStatus.DELETED:
            raise NotFoundError(
                f"项目已删除: {project_id}",
                details={"project_id": project_id},
                message_key="error.not_found",
            )
        return project

    def _next_seq(self, project: Project, field: str) -> int:
        setattr(project, field, getattr(project, field) + 1)
        self._save_project(project)
        return getattr(project, field)

    # ================= 会话与消息 =================

    def create_conversation(self, project_id: str, title: str = "") -> Conversation:
        self._load_project(project_id)
        conversation = Conversation(
            conversation_id=f"C-{project_id}-{self._conv_seq(project_id):04d}",
            project_id=project_id,
            title=title,
        )
        self.docs.save("conversation", conversation.conversation_id,
                       project_id, conversation.to_dict())
        self.audit.record("conversation.created", project_id=project_id,
                          entity_id=conversation.conversation_id)
        return conversation

    def _conv_seq(self, project_id: str) -> int:
        count = self.docs.count("conversation", project_id=project_id)
        return count + 1

    def get_conversation(self, conversation_id: str) -> Conversation:
        return Conversation.model_validate(
            self.docs.get_by_business_id("conversation", conversation_id)
        )

    def list_messages(self, conversation_id: str, limit: int = 200, *,
                      latest: bool = False) -> list[Message]:
        """按时间升序返回消息。

        ``latest=True`` 取**最后** limit 条（会话很长时，默认取最早的 200 条
        会让最新约束永远进不了背景，这是本轮修复的反例之一）。
        """
        filters = {"conversation_id": conversation_id}
        if latest:
            total = self.docs.count("message", filters=filters)
            offset = max(0, total - limit)
            rows = self.docs.list("message", filters=filters, limit=limit, offset=offset)
        else:
            rows = self.docs.list("message", filters=filters, limit=limit)
        return [Message.model_validate(r) for r in rows]

    def add_message(
        self,
        conversation_id: str,
        role: str,
        content: str,
        channel: str = ResponseChannel.RATIONAL.value,
        attachments: list[str] | None = None,
        context_changes: list[str] | None = None,
        trace_id: str | None = None,
        pending_clarifications: list[str] | None = None,
        confirmation_required: bool = False,
    ) -> Message:
        conversation = self.get_conversation(conversation_id)
        message = Message(
            message_id=f"M-{conversation_id}-{self._msg_seq(conversation_id):06d}",
            conversation_id=conversation_id,
            project_id=conversation.project_id,
            role=MessageRole(role),
            channel=ResponseChannel(channel),
            content=content,
            attachments=attachments or [],
            context_changes=context_changes or [],
            trace_id=trace_id,
            pending_clarifications=pending_clarifications or [],
            confirmation_required=confirmation_required,
        )
        self.docs.save("message", message.message_id, conversation.project_id, message.to_dict())
        self.audit.record("message.added", actor=f"role:{role}", project_id=conversation.project_id,
                          entity_type="message", entity_id=message.message_id,
                          payload={"role": role, "channel": channel, "length": len(content)},
                          trace_id=trace_id)
        return message

    def _msg_seq(self, conversation_id: str) -> int:
        return self.docs.count("message", filters={"conversation_id": conversation_id}) + 1

    # ================= 决策上下文 =================

    def create_decision(
        self, project_id: str, problem: str, conversation_id: str | None = None
    ) -> DecisionContext:
        project = self._load_project(project_id)
        seq = self._next_seq(project, "decision_seq")
        decision_id = new_decision_id(project_id, seq)
        context = DecisionContext(
            decision_id=decision_id,
            project_id=project_id,
            problem=problem,
            conversation_id=conversation_id,
            readable_id=self.labels.allocate(decision_id),
            chain_stage="understand",
            chain_completed=[],
        )
        self.docs.save("decision_context", decision_id, project_id, context.to_dict())
        # v1 版本副本：保证任意历史版本可回滚（internal_id 与主实体区分，避免覆盖）
        self._save_decision_version(context)
        self.audit.record("decision.created", project_id=project_id, entity_id=decision_id,
                          payload={"problem": problem})
        return context

    def _save_decision_version(self, context: DecisionContext) -> None:
        doc = context.to_dict()
        doc["internal_id"] = f"{context.decision_id}-v{context.version}"
        self.docs.save("decision_version", f"{context.decision_id}-v{context.version}",
                       context.project_id, doc)

    def get_decision(self, decision_id: str) -> DecisionContext:
        from senta.context.withdrawal import current_context

        context = DecisionContext.model_validate(
            self.docs.get_by_business_id("decision_context", decision_id)
        )
        return current_context(self, context)

    def list_decisions(self, project_id: str) -> list[DecisionContext]:
        from senta.context.withdrawal import current_context

        return [
            current_context(self, DecisionContext.model_validate(d))
            for d in self.docs.list("decision_context", project_id=project_id, limit=10**6)
        ]

    def update_decision_context(
        self, decision_id: str, changes: dict, actor: str = "user"
    ) -> DecisionContext:
        """修改决策上下文并记录版本（不可回写旧版本）。"""
        context = self.get_decision(decision_id)
        before = context.content_hash()
        for key, value in changes.items():
            if not hasattr(context, key):
                from senta.core.errors import ValidationError

                raise ValidationError(f"决策上下文无字段: {key}")
            setattr(context, key, value)
        from senta.context.withdrawal import current_context

        context = current_context(self, context)
        context.version += 1
        context.version_log.append(
            {
                "version": context.version,
                "actor": actor,
                "changed_fields": sorted(changes),
                "before_hash": before,
                "after_hash": context.content_hash(),
                "note": changes.get("_note", ""),
            }
        )
        context.touch()
        self.docs.save("decision_context", decision_id, context.project_id, context.to_dict())
        # 保存完整版本副本，供回滚（decision_version，business_id 唯一）
        self._save_decision_version(context)
        self.audit.record("decision.context_updated", actor=actor, project_id=context.project_id,
                          entity_id=decision_id,
                          payload={"version": context.version, "fields": sorted(changes)})
        return context

    def rollback_decision(self, decision_id: str, target_version: int) -> DecisionContext:
        """回滚到指定版本：生成新版本（内容取自旧版本），旧版本保留不回写。"""
        version_doc = self.docs.get_by_business_id(
            "decision_version", f"{decision_id}-v{target_version}"
        )
        from senta.context.withdrawal import current_context

        restored = current_context(self, DecisionContext.model_validate(version_doc))
        # 重置内部 ID：避免与版本副本的 internal_id 冲突导致互相覆盖
        from senta.core.ids import new_internal_id

        restored.internal_id = new_internal_id()
        current = self.get_decision(decision_id)
        restored.version = current.version + 1
        restored.version_log = list(current.version_log) + [
            {
                "version": restored.version,
                "actor": "system:rollback",
                "changed_fields": ["__rollback__"],
                "before_hash": current.content_hash(),
                "after_hash": restored.content_hash(),
                "note": f"回滚自 v{target_version}",
            }
        ]
        restored.touch()
        self.docs.save("decision_context", decision_id, restored.project_id, restored.to_dict())
        self._save_decision_version(restored)
        self.audit.record("decision.rolled_back", project_id=restored.project_id,
                          entity_id=decision_id,
                          payload={"from": current.version, "to": target_version})
        return restored

    def list_decision_versions(self, decision_id: str) -> list[int]:
        rows = self.docs.list("decision_version", limit=10**6)
        versions = []
        for row in rows:
            if row.get("decision_id") == decision_id:
                versions.append(row.get("version", 0))
        return sorted(set(versions))

    def set_decision_status(self, decision_id: str, status: str) -> DecisionContext:
        context = self.get_decision(decision_id)
        context.status = DecisionContextStatus(status)
        context.touch()
        self.docs.save("decision_context", decision_id, context.project_id, context.to_dict())
        self.audit.record("decision.status_changed", project_id=context.project_id,
                          entity_id=decision_id, payload={"status": status})
        return context

    # ================= 可读编号与九段链（N05.1 / N06.1） =================

    def advance_chain(self, decision_id: str, stage: str) -> DecisionContext:
        """推进九段链；只前不后，重复调用幂等。"""
        context = self.get_decision(decision_id)
        new_state = advance(stage, context.chain_completed, context.chain_stage)
        if (context.chain_stage == new_state["chain_stage"]
                and context.chain_completed == new_state["chain_completed"]):
            return context
        context.chain_stage = new_state["chain_stage"]
        context.chain_completed = new_state["chain_completed"]
        context.touch()
        self.docs.save("decision_context", decision_id, context.project_id, context.to_dict())
        return context

    def chain_state(self, decision_id: str) -> dict:
        context = self.get_decision(decision_id)
        return chain_status(chain_stage=context.chain_stage,
                            chain_completed=context.chain_completed)

    def set_readable_label(self, decision_id: str, label: str) -> dict:
        """给决策起一个人能念的名字；内部 ID 与归属不变。"""
        context = self.get_decision(decision_id)
        record = self.labels.set_custom_label(decision_id, label)
        context.custom_label = str(record.get("custom_label") or "")
        if not context.readable_id:
            context.readable_id = str(record.get("readable_id") or "")
        context.touch()
        self.docs.save("decision_context", decision_id, context.project_id, context.to_dict())
        self.audit.record("decision.labelled", project_id=context.project_id,
                          entity_id=decision_id, payload={"label": context.custom_label})
        return {"decision_id": decision_id, "readable_id": context.readable_id,
                "custom_label": context.custom_label, "display": self.labels.display(decision_id)}

    def add_third_option_candidate(self, decision_id: str, strategy: str,
                                   *, reason: str = "") -> dict:
        """F16.1 / F24.3：把"遗漏的第三类走法"补成候选，交由用户确认后参与评分。

        补出的候选带 ``source=third_option_template`` 与完整适用/失效条件，
        不伪装成模型生成、不直接改推荐结论。
        """
        from senta.decision.third_option import build_third_option

        context = self.get_decision(decision_id)
        result = self.get_result(decision_id)
        rows = result.score_rows if result else []
        candidate = build_third_option(context, rows, strategy)
        if candidate is None:
            raise ConflictError(
                f"当前上下文不适用于策略 {strategy}（可能只有一个可行方案）",
                details={"decision_id": decision_id, "strategy": strategy},
            )
        option = Option(
            option_id=f"O-{decision_id}-T{len(context.options) + 1}",
            name=candidate.name,
            description=candidate.description,
            source="third_option_template",
            cost=candidate.cost,
            resources=candidate.provenance.get("resources", "") if isinstance(candidate.provenance, dict) else "",
            risk=candidate.fails_when,
            provenance={
                "origin": "third_option_review",
                "strategy": strategy,
                "source_option_ids": list(candidate.source_option_ids),
                "applicable_when": candidate.applicable_when,
                "fails_when": candidate.fails_when,
                "resolves_conflict": candidate.resolves_conflict,
                "reason": reason,
                "needs_user_confirmation": True,
            },
        )
        options = list(context.options) + [option]
        self.update_decision_context(
            decision_id, {"options": [o.model_dump(mode="json") for o in options]},
            actor="rule:third_option_review",
        )
        self.advance_chain(decision_id, "compare")
        self.audit.record("decision.third_option_added", project_id=context.project_id,
                          entity_id=decision_id,
                          payload={"strategy": strategy, "option_id": option.option_id})
        return {
            "decision_id": decision_id,
            "option": option.to_dict(),
            "strategy": strategy,
            "needs_user_confirmation": True,
            "note": "候选已进入方案池但尚未获得你的确认；请核对代价与适用条件后再重算。",
        }

    # ================= 决策执行 =================

    def evaluate_decision(self, decision_id: str) -> DecisionResult:
        context = self.get_decision(decision_id)
        # 基线是上一次实际评估的历史结论，而不是本次结果对自身的重复赋值。
        # 即使上下文已更新到新版本，也要保留其历史基线供条件变化解释。
        previous_rows = self.docs.list("decision_result", filters={"decision_id": decision_id}, limit=10**6)
        previous = (
            DecisionResult.model_validate(max(previous_rows, key=lambda row: row.get("created_at", "")))
            if previous_rows else None
        )
        # F23.3：把已存在的自决分支与情景结论一并喂给稳定性指标，
        # 这样"结论稳不稳"来自实际跑过的分支，而不是凭感觉。
        branch_rows = [
            d for d in self.docs.list("decision_branch", project_id=context.project_id, limit=10**6)
            if d.get("decision_id") == decision_id
        ]
        branches = [DecisionBranch.model_validate(d) for d in branch_rows]
        scenario_recs = [
            (d.get("recommended_option_id"), str(d.get("kind") or ""))
            for d in self.docs.list("scenario", project_id=context.project_id, limit=10**6)
            if d.get("decision_id") == decision_id
        ]
        scenario_recs = [oid for oid, kind in scenario_recs if kind in ("normal", "optimistic", "adverse")]
        result = self.engine.evaluate(
            context, branches=branches or None,
            scenario_recommendations=scenario_recs or None,
            readable_id=context.readable_id,
        )
        if previous is not None:
            result.baseline_recommended_option_id = previous.recommended_option_id
            # baseline 也是决策结论的一部分，必须纳入内容哈希与版本化 ID。
            result.reproducible_hash = self.engine.reproducible_hash(context, result)
            result.result_id = f"{decision_id}-v{context.version}-{result.reproducible_hash[:16]}"
        self.docs.save("decision_result", result.result_id, context.project_id, result.to_dict())
        # N06.1：走到"比较方案"这一段；链进度不进内容哈希，不影响可复现结果。
        self.advance_chain(decision_id, "compare")
        self.audit.record("decision.evaluated", actor="rule:engine", project_id=context.project_id,
                          entity_id=decision_id,
                          payload={"recommended": result.recommended_option_id,
                                   "hash": result.reproducible_hash})
        return result

    def get_result(self, decision_id: str) -> DecisionResult | None:
        """取当前上下文版本的最新结果；绝不把历史版本当作当前结论。"""
        context = self.get_decision(decision_id)
        prefix = f"{decision_id}-v{context.version}-"
        rows = [
            row for row in self.docs.list(
                "decision_result", filters={"decision_id": decision_id}, limit=10**6
            )
            if str(row.get("result_id", "")).startswith(prefix)
        ]
        if not rows:
            return None
        return DecisionResult.model_validate(max(rows, key=lambda row: row.get("created_at", "")))

    def simulate_decision(
        self, decision_id: str, name: str, changes: dict
    ) -> tuple[Scenario, bool, str]:
        context = self.get_decision(decision_id)
        scenario, changed, explanation = self.engine.simulate(context, name, changes)
        self.docs.save("scenario", scenario.scenario_id, context.project_id, scenario.to_dict())
        self.audit.record("decision.simulated", actor="rule:engine", project_id=context.project_id,
                          entity_id=decision_id,
                          payload={"scenario": name, "changed": changed,
                                   "recommended": scenario.recommended_option_id})
        return scenario, changed, explanation

    def self_decide(self, decision_id: str, strategies: list[str] | None = None):
        context = self.get_decision(decision_id)
        branch_strategies = [BranchStrategy(s) for s in strategies] if strategies else None
        branches, recommended, reasons, divergences = self.engine.self_decide(
            context, branch_strategies
        )
        for branch in branches:
            self.docs.save("decision_branch", branch.branch_id,
                           context.project_id, branch.to_dict())
        self.audit.record("decision.self_decided", actor="rule:engine",
                          project_id=context.project_id,
                          entity_id=decision_id,
                          payload={"branches": len(branches), "synthesized": recommended})
        return branches, recommended, reasons, divergences

    # ================= 证据 =================

    def register_evidence(
        self,
        project_id: str,
        kind: str,
        raw: bytes,
        title: str = "",
        mime_type: str = "",
        regions: list[dict] | None = None,
        extracted_text: str = "",
        classification: str | None = None,
        extraction_meta: dict | None = None,
    ) -> EvidenceObject:
        project = self._load_project(project_id)
        seq = self._next_seq(project, "evidence_seq")
        evidence_id = new_evidence_id(project_id, seq)
        raw_ref = f"evidence/{evidence_id}/raw"
        self.storage.objects().put(raw_ref, raw, mime_type or "application/octet-stream")
        evidence = EvidenceObject.from_bytes(
            project_id=project_id, evidence_id=evidence_id, kind=EvidenceKind(kind),
            raw=raw, raw_ref=raw_ref, title=title, mime_type=mime_type,
        )
        if regions:
            evidence.regions = [EvidenceRegion.model_validate(r) for r in regions]
        evidence.extracted_text = extracted_text
        if extraction_meta:
            evidence.extraction_meta = dict(extraction_meta)
        if classification:
            evidence.classification = classification
        evidence.status = (
            EvidenceStatus.EXTRACTED if (regions or extracted_text) else EvidenceStatus.INGESTED
        )
        # 去重：相同内容哈希归组
        duplicates = [
            d for d in self.docs.list("evidence", project_id=project_id, limit=10**6)
            if d.get("content_sha256") == evidence.content_sha256
            and d.get("evidence_id") != evidence_id
        ]
        if duplicates:
            evidence.dedup_group = duplicates[0].get("dedup_group") or duplicates[0]["evidence_id"]
        self.docs.save("evidence", evidence_id, project_id, evidence.to_dict())
        self.audit.record("evidence.registered", project_id=project_id, entity_id=evidence_id,
                          payload={"kind": kind, "dedup_group": evidence.dedup_group})
        return evidence

    def get_evidence(self, evidence_id: str) -> EvidenceObject:
        from senta.context.withdrawal import get_withdrawal

        if get_withdrawal(self, evidence_id) is not None:
            raise ConflictError("资料已撤回", details={"evidence_id": evidence_id,
                                                     "reason": "evidence_withdrawn"})
        return EvidenceObject.model_validate(self.docs.get_by_business_id("evidence", evidence_id))

    def list_evidence(self, project_id: str) -> list[EvidenceObject]:
        from senta.context.withdrawal import list_withdrawals, source_ids

        withdrawn = source_ids(list_withdrawals(self, project_id))
        return [
            EvidenceObject.model_validate(d)
            for d in self.docs.list("evidence", project_id=project_id, limit=10**6)
            if d.get("evidence_id") not in withdrawn and d.get("internal_id") not in withdrawn
        ]

    def patch_evidence(self, evidence_id: str, changes: dict) -> EvidenceObject:
        evidence = self.get_evidence(evidence_id)
        for key, value in changes.items():
            if hasattr(evidence, key):
                setattr(evidence, key, value)
        evidence.touch()
        self.docs.save("evidence", evidence_id, evidence.project_id, evidence.to_dict())
        self.audit.record("evidence.patched", project_id=evidence.project_id, entity_id=evidence_id,
                          payload={"fields": sorted(changes)})
        return evidence

    def detect_evidence_conflicts(self, project_id: str) -> list[dict]:
        """冲突检测：同一主题（标题归一化）下结论互斥的证据标记 conflict。"""
        conflicts: list[dict] = []
        evidences = self.list_evidence(project_id)
        for i, a in enumerate(evidences):
            for b in evidences[i + 1:]:
                if a.content_sha256 and a.content_sha256 == b.content_sha256:
                    continue  # 重复内容不算冲突
                if a.title and a.title == b.title and a.extracted_text != b.extracted_text:
                    record = {
                        "evidence_ids": [a.evidence_id, b.evidence_id],
                        "topic": a.title,
                        "detail": "同标题证据内容不一致，需人工确认",
                    }
                    conflicts.append(record)
                    a.conflicts.append(record)
                    b.conflicts.append(record)
                    a.status = EvidenceStatus.CONFLICT
                    b.status = EvidenceStatus.CONFLICT
                    self.docs.save("evidence", a.evidence_id, a.project_id, a.to_dict())
                    self.docs.save("evidence", b.evidence_id, b.project_id, b.to_dict())
        return conflicts

    # ================= 执行 =================

    def create_plan(
        self,
        decision_id: str,
        title: str,
        tasks: list[dict],
        stop_conditions: list[str] | None = None,
    ) -> ExecutionPlan:
        context = self.get_decision(decision_id)
        task_dicts: list[dict] = []
        for raw in tasks:
            task = dict(raw)
            # 治理默认：中高风险任务必须人工确认（可显式覆盖，但不默认关闭确认门）
            task.setdefault(
                "approval_required",
                str(task.get("risk_level", "low")) in ("medium", "high"),
            )
            task_dicts.append(task)
        plan = ExecutionPlan(
            plan_id=f"PL-{decision_id}",
            decision_id=decision_id,
            project_id=context.project_id,
            title=title,
            tasks=[
                PlanTask(task_id=f"T{i + 1:02d}", plan_id=f"PL-{decision_id}", **t)
                for i, t in enumerate(task_dicts)
            ],
            stop_conditions=stop_conditions or [],
        )
        self.docs.save("execution_plan", plan.plan_id, context.project_id, plan.to_dict())
        self.audit.record("plan.created", project_id=context.project_id, entity_id=plan.plan_id,
                          payload={"tasks": len(plan.tasks)})
        return plan

    def get_plan(self, plan_id: str) -> ExecutionPlan:
        return ExecutionPlan.model_validate(self.docs.get_by_business_id("execution_plan", plan_id))

    def update_plan_tasks(self, plan_id: str, tasks: list) -> ExecutionPlan:
        plan = self.get_plan(plan_id)
        plan.tasks = tasks
        plan.touch()
        self.docs.save("execution_plan", plan_id, plan.project_id, plan.to_dict())
        self.audit.record("plan.tasks_updated", project_id=plan.project_id, entity_id=plan_id,
                          payload={"tasks": len(tasks)})
        return plan

    def request_approval(self, plan_id: str, task_id: str | None, reason: str) -> Approval:
        plan = self.get_plan(plan_id)
        approval = Approval(
            approval_id=f"AP-{plan_id}-{len(plan.approvals) + 1:02d}",
            plan_id=plan_id, task_id=task_id, reason=reason,
        )
        plan.approvals.append(approval)
        if task_id:
            for task in plan.tasks:
                if task.task_id == task_id:
                    task.status = TaskStatus.AWAITING_APPROVAL
        self.docs.save("execution_plan", plan_id, plan.project_id, plan.to_dict())
        self.audit.record("approval.requested", project_id=plan.project_id,
                          entity_id=approval.approval_id,
                          payload={"plan_id": plan_id, "task_id": task_id})
        return approval

    def decide_approval(
        self, approval_id: str, approve: bool, decided_by: str, note: str = ""
    ) -> Approval:
        rows = self.docs.list("execution_plan", limit=10**6)
        for row in rows:
            plan = ExecutionPlan.model_validate(row)
            for approval in plan.approvals:
                if approval.approval_id == approval_id:
                    approval.status = (
                        ApprovalStatus.APPROVED if approve else ApprovalStatus.REJECTED
                    )
                    approval.decided_by = decided_by
                    approval.decided_at = self._now_iso()
                    approval.note = note
                    if approval.task_id:
                        for task in plan.tasks:
                            if task.task_id == approval.task_id:
                                task.status = TaskStatus.APPROVED if approve else TaskStatus.PENDING
                    self.docs.save("execution_plan", plan.plan_id, plan.project_id, plan.to_dict())
                    self.audit.record("approval.decided", actor=decided_by,
                                      project_id=plan.project_id,
                                      entity_id=approval_id,
                                      payload={"approved": approve})
                    return approval
        raise NotFoundError(f"审批不存在: {approval_id}")

    def execute_task(self, plan_id: str, task_id: str, executor, approved: bool = False,
                     external_execution_allowed: bool = True) -> ExecutionReceipt:
        """执行任务。executor 为可调用对象（人类/模拟/外部 Agent/连接器）。

        权限与确认门在治理层强制执行；competition Profile 下外部执行一律阻断。
        """
        from senta.governance.risk import check_permission

        plan = self.get_plan(plan_id)
        task = next((t for t in plan.tasks if t.task_id == task_id), None)
        if task is None:
            raise NotFoundError(f"任务不存在: {task_id}")
        # 外部执行判定：仅连接器/外部 Agent 任务可能产生真实外部副作用；
        # 人类与内置模拟执行器属内部动作，仍受确认门约束（competition 下不被误伤）。
        external = str(task.owner_kind) in ("connector", "external_agent")
        if external and not external_execution_allowed:
            raise HighRiskBlockedError(
                f"外部执行已被 Profile 关闭（task={task_id}）",
                details={"task_id": task_id, "reason": "external_execution_disabled"},
            )
        if task.approval_required and not approved:
            check_permission(
                f"task:{task_id}", task.risk_level, approved=False,
                external_execution_allowed=True,
            )
        check_permission(
            f"task:{task_id}", task.risk_level, approved=approved or not task.approval_required,
            external_execution_allowed=True,
        )
        project = self._load_project(plan.project_id)
        seq = self._next_seq(project, "execution_seq")
        execution_id = new_execution_id(plan.project_id, seq)
        started = self._now_iso()
        task.status = TaskStatus.RUNNING
        self.docs.save("execution_plan", plan_id, plan.project_id, plan.to_dict())
        try:
            output = executor(task.input_payload) if callable(executor) else dict(executor)
            status = ReceiptStatus.SUCCEEDED
            error = None
            task.status = TaskStatus.SUCCEEDED
        except Exception as exc:  # 执行失败也要留痕
            output = {}
            status = ReceiptStatus.FAILED
            error = str(exc)
            task.status = TaskStatus.FAILED
        finished = self._now_iso()
        receipt = ExecutionReceipt(
            receipt_id=f"R-{execution_id}",
            execution_id=execution_id,
            task_id=task_id,
            plan_id=plan_id,
            status=status,
            output=output,
            error=error,
            started_at=started,
            finished_at=finished,
            idempotency_key=execution_id,
            compensation={"action": "manual_review", "note": "失败任务需人工或补偿执行器处理"},
        )
        self.docs.save("execution_receipt", receipt.receipt_id, plan.project_id, receipt.to_dict())
        self.docs.save("execution_plan", plan_id, plan.project_id, plan.to_dict())
        self.audit.record("task.executed", project_id=plan.project_id, entity_id=task_id,
                          payload={"execution_id": execution_id,
                                   "status": status.value if hasattr(status, "value") else status})
        return receipt

    # ================= 撤销与复盘（SDA-AGT-003） =================

    def revoke_task(self, plan_id: str, task_id: str, reason: str = "",
                    revoked_by: str = "user") -> ExecutionPlan:
        """撤销任务：仅未终态执行的任务可撤（pending/blocked/awaiting_approval/approved）。

        running 任务不可撤销（已产生副作用，只能走补偿路径）；
        撤销留痕 reason + revoked_by，绝不禁默撤销。
        """
        plan = self.get_plan(plan_id)
        task = next((t for t in plan.tasks if t.task_id == task_id), None)
        if task is None:
            raise NotFoundError(f"任务不存在: {task_id}")
        if task.status not in REVOCABLE_TASK_STATUSES:
            raise ConflictError(
                f"任务当前状态不可撤销: {task.status}"
                f"（可撤销: {[str(s) for s in REVOCABLE_TASK_STATUSES]}；"
                "running 请走补偿路径）"
            )
        task.status = TaskStatus.REVOKED
        task.revoke_reason = reason or "用户撤销"
        task.revoked_by = revoked_by
        plan.touch()
        self.docs.save("execution_plan", plan_id, plan.project_id, plan.to_dict())
        self.audit.record("task.revoked", actor=revoked_by, project_id=plan.project_id,
                          entity_id=task_id,
                          payload={"plan_id": plan_id, "reason": task.revoke_reason})
        return plan

    def create_retrospect(
        self,
        decision_id: str,
        plan_id: str | None = None,
        actual_outcome: str = "",
        actual_result: str = "",
        observations: list[str] | None = None,
        metrics: dict | None = None,
        lessons: list[str] | None = None,
        rating: int | None = None,
        created_by: str = "user",
    ) -> Retrospect:
        """执行后复盘：快照预期（自 DecisionResult）→ 记录实际 → 回写决策上下文。"""
        from senta.execution.reconcile import compare as _compare

        context = self.get_decision(decision_id)
        result = self.get_result(decision_id)
        expected: dict = {}
        if result is not None:
            expected = {
                "option_id": result.recommended_option_id,
                "reasons": list(result.reasons),
                "risks": list(result.risks),
                "reproducible_hash": result.reproducible_hash,
            }
        # F28.4：预期 vs 实际由规则自动比对，不靠人工对照记忆
        comparison = _compare(
            result=result, context=context, actual_outcome=actual_outcome,
            actual_result=actual_result, metrics=metrics, observations=observations or [],
        )
        retrospect = Retrospect(
            retrospect_id=f"RV-{decision_id}-{len(context.retrospect_ids) + 1:02d}",
            decision_id=decision_id,
            plan_id=plan_id,
            project_id=context.project_id,
            expected=expected,
            actual_outcome=actual_outcome,
            actual_result=actual_result,
            observations=observations or [],
            metrics=metrics or {},
            lessons=lessons or [],
            rating=rating,
            created_by=created_by,
            comparison=comparison,
        )
        self.docs.save("retrospect", retrospect.retrospect_id,
                       context.project_id, retrospect.to_dict())
        # 回写决策上下文（只追加关联，不改原结果）
        context.retrospect_ids.append(retrospect.retrospect_id)
        context.touch()
        self.docs.save("decision_context", decision_id, context.project_id, context.to_dict())
        self.audit.record("retrospect.created", actor=created_by, project_id=context.project_id,
                          entity_id=retrospect.retrospect_id,
                          payload={"decision_id": decision_id, "plan_id": plan_id,
                                   "outcome": actual_outcome, "lessons": retrospect.lessons})
        return retrospect

    def list_retrospects(self, decision_id: str) -> list[Retrospect]:
        self.get_decision(decision_id)  # 不存在即 404
        return [
            Retrospect.model_validate(d)
            for d in self.docs.list("retrospect", limit=10**6)
            if d.get("decision_id") == decision_id
        ]

    # ================= 快照与回滚 =================

    def create_snapshot(self, project_id: str, label: str = "") -> dict:
        """可恢复快照：项目 + 决策上下文 + 证据元数据（原文在对象存储，不复制）。"""
        project = self._load_project(project_id)
        snapshot = {
            "snapshot_id": (
                f"SNAP-{project_id}-{self.docs.count('snapshot', project_id=project_id) + 1:04d}"
            ),
            "project_id": project_id,
            "label": label,
            "created_at": self._now_iso(),
            "project": project.to_dict(),
            "decisions": [
                d for d in self.docs.list(
                    "decision_context", project_id=project_id, limit=10**6
                )
            ],
            "conversations": self.docs.list("conversation", project_id=project_id, limit=10**6),
        }
        self.docs.save("snapshot", snapshot["snapshot_id"], project_id, snapshot)
        self.audit.record("snapshot.created", project_id=project_id,
                          entity_id=snapshot["snapshot_id"], payload={"label": label})
        return snapshot

    def restore_snapshot(self, snapshot_id: str) -> str:
        snapshot = self.docs.get_by_business_id("snapshot", snapshot_id)
        project_id = snapshot["project_id"]
        # 删除当前决策与会话（保留消息原文与证据对象）
        for doc in self.docs.list("decision_context", project_id=project_id, limit=10**6):
            self.docs.delete(doc["internal_id"])
        for doc in self.docs.list("conversation", project_id=project_id, limit=10**6):
            self.docs.delete(doc["internal_id"])
        for decision in snapshot["decisions"]:
            self.docs.save("decision_context", decision["decision_id"], project_id, decision)
        for conversation in snapshot["conversations"]:
            self.docs.save("conversation", conversation["conversation_id"],
                           project_id, conversation)
        self.audit.record("snapshot.restored", project_id=project_id,
                          entity_id=snapshot_id, payload={})
        return snapshot_id

    # ================= 工具 =================

    @staticmethod
    def _now_iso() -> str:
        from senta.core.clock import utc_now

        return utc_now().isoformat()
