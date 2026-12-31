"""核心基元：统一 ID、时间、版本、幂等键、trace_id、错误模型、事件模型。"""

from senta.core.ids import (
    IdKind,
    new_decision_id,
    new_evidence_id,
    new_execution_id,
    new_automation_id,
    new_internal_id,
    new_project_id,
)
from senta.core.clock import utc_now, to_iso, from_iso
from senta.core.errors import (
    SDAError,
    ValidationError,
    NotFoundError,
    ConflictError,
    PermissionDeniedError,
    HighRiskBlockedError,
    BudgetExceededError,
    ModelUnavailableError,
    error_envelope,
)
from senta.core.events import EventEnvelope, new_trace_id
from senta.core.hashing import stable_hash, content_hash
from senta.core.versioning import check_compatible, SCHEMA_VERSION

__all__ = [
    "IdKind", "new_project_id", "new_decision_id", "new_evidence_id",
    "new_execution_id", "new_automation_id", "new_internal_id",
    "utc_now", "to_iso", "from_iso",
    "SDAError", "ValidationError", "NotFoundError", "ConflictError",
    "PermissionDeniedError", "HighRiskBlockedError", "BudgetExceededError",
    "ModelUnavailableError", "error_envelope",
    "EventEnvelope", "new_trace_id",
    "stable_hash", "content_hash",
    "check_compatible", "SCHEMA_VERSION",
]
