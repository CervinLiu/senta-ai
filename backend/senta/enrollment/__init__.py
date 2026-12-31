"""SDA 设备入网（SDA-SEC-002，1.0.16）：申请/配对码/审批/心跳/轮换/撤销/恢复。"""

from senta.domain.enrollment import (
    CredentialStatus,
    DeviceCredential,
    EnrollmentRequest,
    EnrollmentStatus,
    PAIRING_MAX_ATTEMPTS,
    PAIRING_TTL_SECONDS,
    generate_pairing_code,
)
from senta.enrollment.service import EnrollmentService

__all__ = [
    "CredentialStatus", "DeviceCredential", "EnrollmentRequest", "EnrollmentService",
    "EnrollmentStatus", "PAIRING_MAX_ATTEMPTS", "PAIRING_TTL_SECONDS",
    "generate_pairing_code",
]
