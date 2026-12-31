"""权限策略与能力 Broker（1.0.17，SDA-GOV-006/007）。

PolicyEngine 把 TaskClassification 落成 ExecutionProfile（等级 → 能力集合/
模型池/审批门）；CapabilityBroker 是高风险工具的唯一授权通道——模型在输出里
写了工具名不会自动取得权限，必须显式授权、可审计、可撤销。

每次自动分权落审计九字段：
classification / classification_reasons / selected_profile /
allowed_capabilities / denied_capabilities / model_pool /
requires_approval / policy_version（+ 八维归属）。
"""

from __future__ import annotations

import secrets
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from senta.core.errors import ConflictError, NotFoundError, PermissionDeniedError
from senta.core.hashing import stable_hash
from senta.domain.base import SdaEntity
from senta.domain.isolation import TaskExecutionStatus
from senta.governance.audit import AuditLog
from senta.isolation.classify import (
    ClassificationResult,
    ClassificationSignals,
    TaskClassifier,
    TaskLevel,
)
from senta.isolation.context import Capability, RequestContext
from senta.isolation.user_guard import ensure_user_access
from senta.storage.base import DocumentRepository

POLICY_VERSION = "1.0.0"

# 等级 → 能力基线（只列允许项；未列即拒绝）
_PROFILE_CAPABILITIES: dict[TaskLevel, tuple[str, ...]] = {
    TaskLevel.L0_OFFLINE_LOCAL: (Capability.LOCAL_COMPUTE.value,),
    TaskLevel.L1_TRIVIAL: (Capability.LOCAL_COMPUTE.value, Capability.READ_PROFILE.value),
    TaskLevel.L2_STANDARD: (
        Capability.LOCAL_COMPUTE.value, Capability.READ_PROFILE.value,
        Capability.MODEL_STANDARD.value, Capability.TOOL_INVOKE.value,
    ),
    TaskLevel.L3_DECISION: (
        Capability.LOCAL_COMPUTE.value, Capability.READ_PROFILE.value,
        Capability.READ_PROJECT_CONTEXT.value, Capability.READ_EVIDENCE.value,
        Capability.WRITE_TASK_STATE.value, Capability.MODEL_STANDARD.value,
        Capability.TOOL_INVOKE.value,
    ),
    TaskLevel.L4_DELIBERATION: (
        Capability.LOCAL_COMPUTE.value, Capability.READ_PROFILE.value,
        Capability.READ_PROJECT_CONTEXT.value, Capability.READ_EVIDENCE.value,
        Capability.WRITE_TASK_STATE.value, Capability.MODEL_STANDARD.value,
        Capability.MODEL_POOL.value, Capability.TOOL_INVOKE.value,
    ),
    TaskLevel.L5_HIGH_RISK: (
        Capability.LOCAL_COMPUTE.value, Capability.READ_PROFILE.value,
        Capability.READ_PROJECT_CONTEXT.value, Capability.READ_EVIDENCE.value,
        Capability.WRITE_TASK_STATE.value, Capability.MODEL_STANDARD.value,
        Capability.TOOL_INVOKE.value, Capability.APPROVAL_REQUEST.value,
        # device:control 与 external:write 不预置——必须经 CapabilityBroker 显式授权
    ),
}

# 等级 → 是否多模型池 / 是否强制审批
_PROFILE_FLAGS: dict[TaskLevel, tuple[bool, bool, int]] = {
    # (model_pool, requires_approval, max_parallel_models)
    TaskLevel.L0_OFFLINE_LOCAL: (False, False, 1),
    TaskLevel.L1_TRIVIAL: (False, False, 1),
    TaskLevel.L2_STANDARD: (False, False, 1),
    TaskLevel.L3_DECISION: (False, False, 1),
    TaskLevel.L4_DELIBERATION: (True, False, 3),
    TaskLevel.L5_HIGH_RISK: (False, True, 1),
}


class ExecutionProfile(BaseModel):
    """等级落成的执行画像：允许/拒绝能力、模型池、审批门。"""

    model_config = ConfigDict(use_enum_values=True)

    level: TaskLevel
    allowed_capabilities: tuple[str, ...] = ()
    denied_capabilities: tuple[str, ...] = ()
    model_pool: bool = False
    max_parallel_models: int = 1
    requires_approval: bool = False
    policy_version: str = POLICY_VERSION

    def allows(self, capability: str) -> bool:
        return capability in self.allowed_capabilities


class PolicyEngine:
    """分类 → 执行画像。纯策略映射，可离线单测。"""

    VERSION = POLICY_VERSION

    def profile_for(self, result: ClassificationResult) -> ExecutionProfile:
        level = result.level
        if isinstance(level, str):
            level = TaskLevel(level)
        allowed = _PROFILE_CAPABILITIES[level]
        model_pool, requires_approval, parallel = _PROFILE_FLAGS[level]
        # 拒绝集合 = 全集 - 允许集合（显式声明，便于前端展示与审计）
        all_caps = {c.value for c in Capability}
        denied = tuple(sorted(all_caps - set(allowed)))
        return ExecutionProfile(
            level=level,
            allowed_capabilities=tuple(allowed),
            denied_capabilities=denied,
            model_pool=model_pool,
            max_parallel_models=parallel,
            requires_approval=requires_approval,
            policy_version=self.VERSION,
        )

    def fingerprint(self, profile: ExecutionProfile) -> str:
        return stable_hash(profile.model_dump(mode="json"))


class CapabilityGrant(SdaEntity):
    model_config = ConfigDict(use_enum_values=True)

    grant_id: str
    task_id: str
    tenant_id: str
    user_id: str
    capability: str
    granted_by: str = ""
    reason: str = ""
    revoked: bool = False
    revoke_reason: str = ""


# 必须经 Broker 显式授权的高风险能力（不随等级预置）
BROKER_GATED_CAPABILITIES = (
    Capability.DEVICE_CONTROL.value,
    Capability.EXTERNAL_WRITE.value,
    Capability.NET_OUTBOUND.value,
)


class CapabilityBroker:
    """高风险能力授权通道：显式授予、可撤销、全程审计。

    任务侧只能请求；授予必须由用户/管理员侧显式发起；
    L5 之外申请 BROKER_GATED_CAPABILITIES 一律拒绝。
    """

    KIND = "task_capability_grant"

    def __init__(self, docs: DocumentRepository, audit: AuditLog) -> None:
        self._docs = docs
        self._audit = audit

    def request(self, context: RequestContext, task_id: str, capability: str,
                reason: str = "") -> CapabilityGrant:
        """任务侧申请（不授予）：记录请求，等待授权侧决断。"""
        if capability not in BROKER_GATED_CAPABILITIES:
            raise PermissionDeniedError(
                f"能力 {capability} 不需要 Broker 授权（按等级画像放行）",
                details={"capability": capability, "reason": "not_broker_gated"},
                message_key="security.capability_denied",
            )
        grant = CapabilityGrant(
            grant_id=f"CG-{secrets.token_hex(8)}",
            task_id=task_id, tenant_id=context.tenant_id, user_id=context.user_id,
            capability=capability, reason=reason,
        )
        self._docs.save(self.KIND, grant.grant_id, None, grant.to_dict())
        self._audit.record(
            "capability.requested", actor=context.identity_id or context.user_id,
            entity_type="capability_grant", entity_id=grant.grant_id,
            payload={**context.audit_payload(), "task_id": task_id,
                     "capability": capability},
        )
        return grant

    def grant(self, context: RequestContext, grant_id: str, decided_by: str = "",
              note: str = "") -> CapabilityGrant:
        """授权侧显式授予（用户/管理员路径；任务路径不可达本方法）。"""
        grant = self._load(context, grant_id)
        if grant.revoked:
            raise ConflictError("授权已撤销，不能重新授予")
        grant.granted_by = decided_by or context.identity_id or context.user_id
        grant.reason = grant.reason or note
        grant.revoke_reason = ""
        self._docs.save(self.KIND, grant_id, None, grant.to_dict())
        self._audit.record(
            "capability.granted", actor=grant.granted_by,
            entity_type="capability_grant", entity_id=grant_id,
            payload={**context.audit_payload(), "task_id": grant.task_id,
                     "capability": grant.capability},
        )
        return grant

    def revoke(self, context: RequestContext, grant_id: str, reason: str = "") -> CapabilityGrant:
        grant = self._load(context, grant_id)
        grant.revoked = True
        grant.revoke_reason = reason or "撤销授权"
        self._docs.save(self.KIND, grant_id, None, grant.to_dict())
        self._audit.record(
            "capability.revoked", actor=context.identity_id or context.user_id,
            entity_type="capability_grant", entity_id=grant_id,
            payload={**context.audit_payload(), "task_id": grant.task_id,
                     "capability": grant.capability, "reason": grant.revoke_reason},
        )
        return grant

    def has_grant(self, context: RequestContext, task_id: str, capability: str) -> bool:
        for row in self._docs.list(self.KIND, limit=10**6):
            if (row.get("task_id") == task_id and row.get("capability") == capability
                    and not row.get("revoked") and row.get("granted_by")):
                return True
        return False

    def list_grants(self, context: RequestContext, task_id: str = "") -> list[CapabilityGrant]:
        rows = self._docs.list(self.KIND, limit=10**6)
        out = []
        for row in rows:
            if row.get("user_id") != context.user_id:
                continue
            if task_id and row.get("task_id") != task_id:
                continue
            out.append(CapabilityGrant.model_validate(row))
        return out

    def _load(self, context: RequestContext, grant_id: str) -> CapabilityGrant:
        doc = self._docs.get_by_business_id(self.KIND, grant_id)
        grant = CapabilityGrant.model_validate(doc)
        ensure_user_access(context, grant)
        return grant


class TaskClassification(SdaEntity):
    """分级记录（落库 + 审计九字段的载体）。"""

    model_config = ConfigDict(use_enum_values=True)

    classification_id: str
    task_id: str
    tenant_id: str
    user_id: str
    level: str
    reasons: list[str] = Field(default_factory=list)
    selected_profile: dict = Field(default_factory=dict)
    allowed_capabilities: tuple[str, ...] = ()
    denied_capabilities: tuple[str, ...] = ()
    model_pool: bool = False
    requires_approval: bool = False
    policy_version: str = POLICY_VERSION
    fingerprint: str = ""


class ClassificationService:
    """分类 + 画像 + 审计一条链。每次自动分权都留九字段记录。"""

    KIND = "task_classification"

    def __init__(self, docs: DocumentRepository, audit: AuditLog,
                 classifier: TaskClassifier | None = None,
                 policy: PolicyEngine | None = None) -> None:
        self._docs = docs
        self._audit = audit
        self._classifier = classifier or TaskClassifier()
        self._policy = policy or PolicyEngine()

    def classify_task(self, context: RequestContext, task_id: str,
                      signals: ClassificationSignals) -> tuple[TaskClassification, ExecutionProfile]:
        result = self._classifier.classify(signals)
        profile = self._policy.profile_for(result)
        record = TaskClassification(
            classification_id=f"TC-{secrets.token_hex(8)}",
            task_id=task_id,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            level=str(result.level),
            reasons=list(result.reasons),
            selected_profile=profile.model_dump(mode="json"),
            allowed_capabilities=profile.allowed_capabilities,
            denied_capabilities=profile.denied_capabilities,
            model_pool=profile.model_pool,
            requires_approval=profile.requires_approval,
            policy_version=profile.policy_version,
            fingerprint=result.fingerprint(),
        )
        self._docs.save(self.KIND, record.classification_id, None, record.to_dict())
        self._audit.record(
            "task.classified", actor=context.identity_id or context.user_id,
            entity_type="task_classification", entity_id=record.classification_id,
            payload={
                **context.audit_payload(),
                "classification": record.level,
                "classification_reasons": record.reasons,
                "selected_profile": record.selected_profile,
                "allowed_capabilities": list(record.allowed_capabilities),
                "denied_capabilities": list(record.denied_capabilities),
                "model_pool": record.model_pool,
                "requires_approval": record.requires_approval,
                "policy_version": record.policy_version,
            },
        )
        return record, profile

    def get(self, context: RequestContext, task_id: str) -> TaskClassification | None:
        rows = [r for r in self._docs.list(self.KIND, limit=10**6)
                if r.get("task_id") == task_id and r.get("user_id") == context.user_id]
        if not rows:
            return None
        return TaskClassification.model_validate(rows[-1])
