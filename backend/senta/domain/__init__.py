"""领域包：SDA 全部核心实体。禁止跨层反向依赖。"""

from senta.domain.project import Project, ProjectStatus
from senta.domain.conversation import Conversation, Message, MessageRole, ResponseChannel
from senta.domain.context import (
    DecisionContext,
    DecisionContextStatus,
    Option,
    Goal,
    Preference,
    PreferenceKind,
    Constraint,
    ConstraintKind,
    Unknown,
    Fact,
    StatementKind,
)
from senta.domain.evidence import (
    EvidenceObject,
    EvidenceRegion,
    EvidenceKind,
    EvidenceStatus,
)
from senta.domain.decision_result import (
    DecisionResult,
    DecisionBranch,
    BranchStrategy,
    Scenario,
    ThirdOption,
    ThirdOptionKind,
    ScoreRow,
)
from senta.domain.execution import (
    ExecutionPlan,
    PlanTask,
    Approval,
    ExecutionReceipt,
    TaskStatus,
    OwnerKind,
    ApprovalStatus,
    ReceiptStatus,
)
from senta.domain.user import UserProfileItem, ProfileItemKind
from senta.domain.automation import Automation, AutomationRun, TriggerKind, AutomationStatus
from senta.domain.connector import ConnectorManifest, RiskLevel
from senta.domain.model_call import ModelCall

__all__ = [
    "Project", "ProjectStatus",
    "Conversation", "Message", "MessageRole", "ResponseChannel",
    "DecisionContext", "DecisionContextStatus", "Option", "Goal", "Preference",
    "PreferenceKind", "Constraint", "ConstraintKind", "Unknown", "Fact", "StatementKind",
    "EvidenceObject", "EvidenceRegion", "EvidenceKind", "EvidenceStatus",
    "DecisionResult", "DecisionBranch", "BranchStrategy", "Scenario",
    "ThirdOption", "ThirdOptionKind", "ScoreRow",
    "ExecutionPlan", "PlanTask", "Approval", "ExecutionReceipt",
    "TaskStatus", "OwnerKind", "ApprovalStatus", "ReceiptStatus",
    "UserProfileItem", "ProfileItemKind",
    "Automation", "AutomationRun", "TriggerKind", "AutomationStatus",
    "ConnectorManifest", "RiskLevel",
    "ModelCall",
]
