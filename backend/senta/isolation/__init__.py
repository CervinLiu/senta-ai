"""SDA 隔离体系（1.0.17，SDA-ISO-001/002/003）。

三层隔离：
    用户/租户隔离 → 任务/会话隔离 → 工具/文件/模型/执行权限隔离

对外暴露：
- RequestContext：八维上下文（tenant/user/identity/project/task/session/workspace/capability_scope）
- TaskRuntimeService：任务运行时（四 ID 一对一生效）
- ProjectionService：受控只读投影（快照 + 提案）
- WorkspaceSandbox / SandboxPolicy：任务工作区与配额
- UserScopedRepository / ensure_user_access：跨用户双重拒绝
- TaskClassifier / ClassificationSignals / ClassificationResult：任务分级（含意图关键词兜底）
- derive_action_category：从自然语言意图推导风险类别（F-83）
- PolicyEngine / ExecutionProfile：分级执行策略
- CapabilityBroker / CapabilityGrant / BROKER_GATED_CAPABILITIES：门控能力授权与审计
- ClassificationService：分类持久化服务
- Region / RegionResolver / NetworkPolicy / RegionalModelRouter / RegionAuditLog：IP 区域路由
"""

from senta.isolation.classify import (
    LEVEL_ORDER,
    ClassificationResult,
    ClassificationSignals,
    TaskClassifier,
    TaskLevel,
    derive_action_category,
)
from senta.isolation.context import (
    MINIMAL_SCOPE,
    Capability,
    RequestContext,
    context_from_headers,
    validate_id_component,
)
from senta.isolation.policy import (
    BROKER_GATED_CAPABILITIES,
    POLICY_VERSION,
    CapabilityBroker,
    CapabilityGrant,
    ClassificationService,
    ExecutionProfile,
    PolicyEngine,
    TaskClassification,
)
from senta.isolation.projection import ProjectionService
from senta.isolation.region import (
    SAFE_DEFAULT_ORDER,
    NetworkPolicy,
    Region,
    RegionAuditLog,
    RegionResolution,
    RegionResolver,
    RegionalModelRouter,
    RouteVerdict,
)
from senta.isolation.sandbox import SandboxPolicy, WorkspaceSandbox, policy_from_config
from senta.isolation.task_runtime import TaskRuntimeService
from senta.isolation.user_guard import (
    USER_SCOPED_KINDS,
    UserScopedRepository,
    ensure_doc_user_access,
    ensure_user_access,
)

__all__ = [
    "MINIMAL_SCOPE",
    "Capability",
    "RequestContext",
    "context_from_headers",
    "validate_id_component",
    "ProjectionService",
    "SandboxPolicy",
    "WorkspaceSandbox",
    "policy_from_config",
    "TaskRuntimeService",
    "USER_SCOPED_KINDS",
    "UserScopedRepository",
    "ensure_doc_user_access",
    "ensure_user_access",
    # classify
    "TaskLevel",
    "LEVEL_ORDER",
    "derive_action_category",
    "ClassificationSignals",
    "ClassificationResult",
    "TaskClassifier",
    # policy
    "POLICY_VERSION",
    "ExecutionProfile",
    "PolicyEngine",
    "CapabilityGrant",
    "BROKER_GATED_CAPABILITIES",
    "CapabilityBroker",
    "TaskClassification",
    "ClassificationService",
    # region
    "Region",
    "SAFE_DEFAULT_ORDER",
    "RegionResolution",
    "RegionResolver",
    "NetworkPolicy",
    "RouteVerdict",
    "RegionalModelRouter",
    "RegionAuditLog",
]
