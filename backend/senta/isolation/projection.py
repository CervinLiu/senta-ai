"""受控只读投影（1.0.17，SDA-ISO-002）。

用户画像与项目核心上下文对任务只以投影形态开放：

    user_graph_snapshot   任务可读，任务不能直接改原始图谱
    core_context_snapshot 任务可读，任务不能覆盖原始版本
    proposed_profile_updates 任务只能提出变更，必须经策略和确认

保证：
- 快照是深拷贝副本，读路径再深拷贝返回——调用方持引用也无法回写；
- 提案只进 proposal 存储，user_profile_item 原始文档永不被任务路径触碰；
- 落库（apply）只能由用户侧显式触发，且仅 approved→applied 一条链。
"""

from __future__ import annotations

import copy
import secrets

from senta.core.errors import ConflictError, NotFoundError, PermissionDeniedError
from senta.core.hashing import stable_hash
from senta.domain.isolation import (
    ContextSnapshot,
    ProposedProfileUpdate,
    ProposalStatus,
    SnapshotKind,
)
from senta.domain.user import ProfileItemKind, UserProfileItem
from senta.governance.audit import AuditLog
from senta.isolation.context import RequestContext
from senta.isolation.user_guard import ensure_doc_user_access, ensure_user_access
from senta.storage.base import DocumentRepository

KIND_SNAPSHOT = "context_snapshot"
KIND_PROPOSAL = "profile_proposal"
KIND_PROFILE = "user_profile_item"

# 提案合法状态链：pending → approved → applied；pending → rejected/withdrawn
_PROPOSAL_DECISIONS = {
    ProposalStatus.PENDING: (ProposalStatus.APPROVED, ProposalStatus.REJECTED,
                             ProposalStatus.WITHDRAWN),
    ProposalStatus.APPROVED: (ProposalStatus.APPLIED,),
}


class ProjectionService:
    """投影与提案的唯一写入路径。任务侧只读快照、只提提案。"""

    def __init__(self, docs: DocumentRepository, audit: AuditLog) -> None:
        self._docs = docs
        self._audit = audit

    # ---------- 用户图谱投影 ----------

    def snapshot_user_graph(
        self, context: RequestContext, items: list[UserProfileItem]
    ) -> ContextSnapshot:
        """把用户画像条目复制为只读投影。

        仅收录未软删条目；AI 推测条目标注来源，任务可读但不得当作用户原话
        （转写/画像纠正的"不伪装原话"原则同源）。
        """
        if not items:
            entries: list[dict] = []
        else:
            for item in items:
                ensure_user_access(context, item)  # 别人的画像一条都不许进投影
            entries = [
                {
                    "item_id": item.item_id,
                    "kind": item.kind.value if hasattr(item.kind, "value") else str(item.kind),
                    "statement": item.statement,
                    "confidence": item.confidence,
                    "source": item.source,
                    "is_inference": (
                        item.kind == ProfileItemKind.AI_INFERENCE
                        or str(getattr(item.kind, "value", item.kind)) == ProfileItemKind.AI_INFERENCE.value
                    ),
                }
                for item in items if not item.deleted
            ]
        snapshot = ContextSnapshot(
            snapshot_id=f"UGS-{secrets.token_hex(8)}",
            task_id=context.task_id,
            kind=SnapshotKind.USER_GRAPH,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            project_id=context.project_id,
            source_ids=[i.item_id for i in items],
            content={"items": copy.deepcopy(entries)},
        )
        snapshot.content_digest = stable_hash(snapshot.content)
        self._docs.save(KIND_SNAPSHOT, snapshot.snapshot_id,
                        context.project_id or None, snapshot.to_dict())
        self._audit.record(
            "projection.user_graph_created", actor=context.identity_id or context.user_id,
            project_id=context.project_id or None, entity_type="context_snapshot",
            entity_id=snapshot.snapshot_id,
            payload={**context.audit_payload(), "items": len(entries)},
        )
        return snapshot

    # ---------- 核心上下文投影 ----------

    def snapshot_core_context(
        self, context: RequestContext, core_context: dict
    ) -> ContextSnapshot:
        """项目核心上下文的只读副本：任务读它，覆盖它不影响原始版本。"""
        snapshot = ContextSnapshot(
            snapshot_id=f"CCS-{secrets.token_hex(8)}",
            task_id=context.task_id,
            kind=SnapshotKind.CORE_CONTEXT,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            project_id=context.project_id,
            content=copy.deepcopy(core_context),
        )
        snapshot.content_digest = stable_hash(snapshot.content)
        self._docs.save(KIND_SNAPSHOT, snapshot.snapshot_id,
                        context.project_id or None, snapshot.to_dict())
        self._audit.record(
            "projection.core_context_created", actor=context.identity_id or context.user_id,
            project_id=context.project_id or None, entity_type="context_snapshot",
            entity_id=snapshot.snapshot_id,
            payload={**context.audit_payload(),
                     "keys": sorted(core_context.keys())[:20]},
        )
        return snapshot

    # ---------- 快照读取 ----------

    def get_snapshot(self, context: RequestContext, snapshot_id: str) -> ContextSnapshot:
        doc = self._docs.get_by_business_id(KIND_SNAPSHOT, snapshot_id)
        ensure_doc_user_access(context, doc)
        snapshot = ContextSnapshot.model_validate(doc)
        # 再深拷贝：调用方改返回对象动不了存储里的副本
        snapshot.content = copy.deepcopy(snapshot.content)
        return snapshot

    def list_snapshots(self, context: RequestContext, task_id: str = "",
                       kind: str = "") -> list[ContextSnapshot]:
        filters = {"task_id": task_id} if task_id else None
        if kind:
            filters = {**(filters or {}), "kind": kind}
        rows = self._docs.list(KIND_SNAPSHOT, project_id=context.project_id or None,
                               filters=filters, limit=200)
        out = []
        for row in rows:
            if row.get("user_id") != context.user_id:
                continue
            snapshot = ContextSnapshot.model_validate(row)
            snapshot.content = copy.deepcopy(snapshot.content)
            out.append(snapshot)
        return out

    # ---------- 画像变更提案 ----------

    def propose_profile_update(
        self,
        context: RequestContext,
        statement: str,
        kind: str = ProfileItemKind.EXPLICIT_PREFERENCE.value,
        reason: str = "",
        target_item_id: str = "",
    ) -> ProposedProfileUpdate:
        """任务提出画像变更：只写提案，绝不触碰原始画像文档。"""
        proposal = ProposedProfileUpdate(
            proposal_id=f"PPU-{secrets.token_hex(8)}",
            task_id=context.task_id,
            user_id=context.user_id,
            project_id=context.project_id,
            tenant_id=context.tenant_id,
            target_item_id=target_item_id,
            kind=kind,
            statement=statement,
            reason=reason,
            trace_id=context.audit_payload().get("trace_id", ""),
        )
        self._docs.save(KIND_PROPOSAL, proposal.proposal_id,
                        context.project_id or None, proposal.to_dict())
        self._audit.record(
            "profile.proposal_created", actor=context.identity_id or context.user_id,
            project_id=context.project_id or None, entity_type="profile_proposal",
            entity_id=proposal.proposal_id,
            payload={**context.audit_payload(), "target_item_id": target_item_id,
                     "statement_length": len(statement)},
        )
        return proposal

    def get_proposal(self, context: RequestContext, proposal_id: str) -> ProposedProfileUpdate:
        doc = self._docs.get_by_business_id(KIND_PROPOSAL, proposal_id)
        ensure_doc_user_access(context, doc)
        return ProposedProfileUpdate.model_validate(doc)

    def list_proposals(self, context: RequestContext, status: str = "") -> list:
        rows = self._docs.list(KIND_PROPOSAL, project_id=context.project_id or None, limit=200)
        out = []
        for row in rows:
            if row.get("user_id") != context.user_id:
                continue
            if status and row.get("status") != status:
                continue
            out.append(row)
        return out

    def decide_proposal(
        self, context: RequestContext, proposal_id: str, approve: bool,
        decided_by: str = "", note: str = "",
    ) -> ProposedProfileUpdate:
        """用户决断提案：仅本人可决；pending → approved/rejected/withdrawn。"""
        proposal = self.get_proposal(context, proposal_id)
        current = ProposalStatus(proposal.status)
        if current != ProposalStatus.PENDING:
            raise ConflictError(f"提案已决断，不能重复决定: {proposal.status}")
        proposal.status = ProposalStatus.APPROVED if approve else ProposalStatus.REJECTED
        proposal.decided_by = decided_by or context.identity_id or context.user_id
        proposal.decided_note = note
        proposal.touch()
        self._docs.save(KIND_PROPOSAL, proposal_id, proposal.project_id or None,
                        proposal.to_dict())
        self._audit.record(
            "profile.proposal_decided", actor=proposal.decided_by,
            project_id=proposal.project_id or None, entity_type="profile_proposal",
            entity_id=proposal_id,
            payload={**context.audit_payload(), "approved": approve},
        )
        return proposal

    def apply_proposal(self, context: RequestContext, proposal_id: str) -> UserProfileItem:
        """把已批准提案落库为正式画像条目。仅 approved 可落；任务路径不可达。"""
        proposal = self.get_proposal(context, proposal_id)
        if ProposalStatus(proposal.status) != ProposalStatus.APPROVED:
            raise ConflictError(
                f"仅已批准提案可落库（当前 {proposal.status}）——任务侧只能提案，"
                "落库必须经用户显式批准"
            )
        if proposal.target_item_id:
            existing = UserProfileItem.model_validate(
                self._docs.get_by_business_id(KIND_PROFILE, proposal.target_item_id)
            )
            ensure_doc_user_access(context, existing.to_dict())
            existing.statement = proposal.statement
            existing.touch()
            self._docs.save(KIND_PROFILE, existing.item_id,
                            proposal.project_id or None, existing.to_dict())
            item = existing
        else:
            item = UserProfileItem(
                item_id=f"UPI-{secrets.token_hex(8)}",
                user_id=context.user_id,
                kind=ProfileItemKind(proposal.kind),
                statement=proposal.statement,
                source=f"proposal:{proposal.proposal_id}",
                editable=True,
            )
            self._docs.save(KIND_PROFILE, item.item_id, proposal.project_id or None,
                            item.to_dict())
        proposal.status = ProposalStatus.APPLIED
        proposal.touch()
        self._docs.save(KIND_PROPOSAL, proposal_id, proposal.project_id or None,
                        proposal.to_dict())
        self._audit.record(
            "profile.proposal_applied", actor=context.identity_id or context.user_id,
            project_id=proposal.project_id or None, entity_type="profile_proposal",
            entity_id=proposal_id,
            payload={**context.audit_payload(), "item_id": item.item_id},
        )
        return item
