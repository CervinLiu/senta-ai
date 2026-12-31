"""身份模型（SDA-SEC-001，1.0.16）：五类身份、主体与权限范围。

身份类型区分"谁在调用"——用户、服务、设备、管理员、内部工作者各自的能力
边界不同；权限范围（scopes）是能力标签，与身份类型组合决定放行与否。
管理面接口（入网审批/密钥管理/设备撤销）与普通面接口强制分离。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class IdentityType(str, Enum):
    USER = "user"                    # 终端用户（Senta App / 网站）
    SERVICE = "service"              # 后台服务（自有微服务）
    DEVICE = "device"                # 入网设备（Senta Box / 比赛硬件 / 第三方）
    ADMIN = "admin"                  # 平台管理员
    INTERNAL_WORKER = "internal_worker"  # 内部工作者（运维/值班 bot）


# 权限范围常量（能力标签，细粒度追加不得复用旧义）
SCOPE_READ = "sda:read"
SCOPE_WRITE = "sda:write"
SCOPE_ENROLLMENT_ADMIN = "enrollment:admin"   # 入网审批/拒绝
SCOPE_DEVICE_ADMIN = "device:admin"           # 设备撤销/恢复/密钥轮换审批
SCOPE_KEY_ADMIN = "key:admin"                 # API Key 管理
SCOPE_TOKEN_ISSUE = "token:issue"             # 签发短期令牌
# 管理面休眠预留（SDA-SEC-003，2.0.0）：五个 admin scope 与端点组一一对应。
# 休眠态由 admin_gate 开关把关、不依赖 scope 缺失——dev/test 匿名主体持
# ALL_SCOPES，"无 scope"不等于"休眠"；放权后 scope 才成为实际门禁。
SCOPE_TENANT_ADMIN = "tenant:admin"           # 租户管理面
SCOPE_USER_ADMIN = "user:admin"               # 用户管理面
SCOPE_AUDIT_ADMIN = "audit:admin"             # 审计查询面
SCOPE_CAPABILITY_ADMIN = "capability:admin"   # 能力授权管理面
SCOPE_REGION_ADMIN = "region:admin"           # 区域策略管理面

ALL_SCOPES = (
    SCOPE_READ, SCOPE_WRITE, SCOPE_ENROLLMENT_ADMIN,
    SCOPE_DEVICE_ADMIN, SCOPE_KEY_ADMIN, SCOPE_TOKEN_ISSUE,
    SCOPE_TENANT_ADMIN, SCOPE_USER_ADMIN, SCOPE_AUDIT_ADMIN,
    SCOPE_CAPABILITY_ADMIN, SCOPE_REGION_ADMIN,
)

# 各身份类型的默认 scope 集合（显式声明，不靠推断）
DEFAULT_SCOPES: dict[IdentityType, frozenset[str]] = {
    IdentityType.USER: frozenset({SCOPE_READ, SCOPE_WRITE}),
    IdentityType.SERVICE: frozenset({SCOPE_READ, SCOPE_WRITE}),
    IdentityType.DEVICE: frozenset({SCOPE_READ, SCOPE_WRITE}),
    IdentityType.ADMIN: frozenset(ALL_SCOPES),
    IdentityType.INTERNAL_WORKER: frozenset({SCOPE_READ, SCOPE_WRITE, SCOPE_DEVICE_ADMIN}),
}


@dataclass(frozen=True)
class Principal:
    """一次已认证调用的主体。scopes 冻结——认证后不得就地扩权。"""

    identity_type: IdentityType
    identity_id: str
    tenant_id: str
    scopes: frozenset[str] = field(default_factory=frozenset)
    key_id: str = ""          # 认证所用的 API Key ID（轮换/撤销审计归因）
    token_jti: str = ""       # 短期令牌 ID（如经令牌认证）

    @property
    def label(self) -> str:
        return f"{self.identity_type.value}:{self.identity_id}"

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def to_dict(self) -> dict:
        return {
            "identity_type": self.identity_type.value,
            "identity_id": self.identity_id,
            "tenant_id": self.tenant_id,
            "scopes": sorted(self.scopes),
            "key_id": self.key_id,
            "token_jti": self.token_jti,
        }


# 未装配任何认证材料时的开发态主体（生产 Profile 启动时强制拒绝，见 app 启动校验）
ANONYMOUS_PRINCIPAL = Principal(
    identity_type=IdentityType.SERVICE,
    identity_id="anonymous",
    tenant_id="default",
    scopes=frozenset(ALL_SCOPES),
)
