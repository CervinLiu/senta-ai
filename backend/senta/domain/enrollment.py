"""设备入网领域模型（SDA-SEC-002，1.0.16）：入网申请、配对码语义、设备凭据。

生命周期：
  申请(pending) --配对码--> 批准(approved→设备+凭据 active) | 拒绝(rejected)
  配对码：一次性（成功消费即废）、带过期（TTL）、失败尝试计数锁定；
  设备凭据：active --rotate-key--> active(新版本) | --revoke--> revoked --restore--> active。
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.domain.base import SdaEntity


class EnrollmentStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class CredentialStatus(str, Enum):
    ACTIVE = "active"
    REVOKED = "revoked"


# 配对码字符集：去掉易混淆字符（0/O/1/I/L/S5/B8），人工核对不出错
_PAIRING_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
PAIRING_CODE_LENGTH = 8

# 配对码默认有效期与失败锁定阈值
PAIRING_TTL_SECONDS = 900
PAIRING_MAX_ATTEMPTS = 5


class EnrollmentRequest(SdaEntity):
    """一次设备入网申请（Senta App / Senta Box / 比赛硬件 / 第三方设备）。"""

    request_id: str
    device_name: str
    device_kind: str = "sensor"           # sensor/actuator/gate/display/bridge
    capabilities: list[str] = Field(default_factory=list)
    public_key: str = ""                  # 设备 Ed25519 公钥（PEM 或 base64 裸钥）
    tenant_id: str = "default"
    status: EnrollmentStatus = EnrollmentStatus.PENDING
    pairing_code_hash: str = ""           # 只存哈希；明文创建时返回一次
    pairing_expires_at: str = ""
    pairing_attempts: int = 0
    pairing_consumed: bool = False
    decided_by: str = ""
    decided_at: str = ""
    reject_reason: str = ""
    device_id: str = ""                   # 批准后登记的设备 ID
    note: str = ""


class DeviceCredential(SdaEntity):
    """一台入网设备的凭证：公钥 + 版本 + 状态 + 心跳账本。"""

    credential_id: str
    device_id: str
    tenant_id: str
    public_key: str
    key_version: int = 1
    status: CredentialStatus = CredentialStatus.ACTIVE
    identity_type: str = "device"
    revoked_at: str = ""
    revoke_reason: str = ""
    restored_at: str = ""
    rotated_from_version: int = 0
    last_heartbeat_at: str = ""
    heartbeat_count: int = 0
    request_id: str = ""                  # 来源入网申请（审计链）


def generate_pairing_code(length: int = PAIRING_CODE_LENGTH) -> str:
    """一次性配对码（去混淆字符集，加密随机）。"""
    import secrets

    return "".join(secrets.choice(_PAIRING_ALPHABET) for _ in range(length))
