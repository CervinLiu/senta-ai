"""SDA 安全认证层（SDA-SEC-001，1.0.16 Commercial-Ready Framework Baseline）。

能力全集：
- identities：五类身份（user/service/device/admin/internal_worker）+ 权限范围；
- keys：API Key 哈希存储/创建/轮换/撤销（明文只现一次）；
- tokens：短期 Access Token + Refresh 轮换 + 家庭级重放检测；
- device_auth：Ed25519 设备签名 + 时间戳窗口 + nonce 防重放；
- failed_auth：认证失败滑动窗口锁定（防在线爆破）；
- redaction：日志/错误信封/审计 payload 出口脱敏。
"""

from senta.auth.device_auth import DeviceSignatureVerifier, verify_ed25519
from senta.auth.failed_auth import FailedAuthLimiter
from senta.auth.identities import (
    ALL_SCOPES,
    ANONYMOUS_PRINCIPAL,
    DEFAULT_SCOPES,
    IdentityType,
    Principal,
    SCOPE_DEVICE_ADMIN,
    SCOPE_ENROLLMENT_ADMIN,
    SCOPE_KEY_ADMIN,
    SCOPE_READ,
    SCOPE_TOKEN_ISSUE,
    SCOPE_WRITE,
)
from senta.auth.keys import ApiKeyManager, generate_api_key, hash_api_key
from senta.auth.redaction import redact, redact_mapping
from senta.auth.tokens import TokenService

__all__ = [
    "ALL_SCOPES", "ANONYMOUS_PRINCIPAL", "ApiKeyManager", "DEFAULT_SCOPES",
    "DeviceSignatureVerifier", "FailedAuthLimiter", "IdentityType", "Principal",
    "SCOPE_DEVICE_ADMIN", "SCOPE_ENROLLMENT_ADMIN", "SCOPE_KEY_ADMIN",
    "SCOPE_READ", "SCOPE_TOKEN_ISSUE", "SCOPE_WRITE",
    "TokenService", "generate_api_key", "hash_api_key", "redact", "redact_mapping",
    "verify_ed25519",
]
