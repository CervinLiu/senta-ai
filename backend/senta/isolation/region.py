"""IP 与区域模型路由（1.0.17，SDA-GOV-008）：RegionResolver + NetworkPolicy + RegionalModelRouter。

定位声明（写进审计与报告的同款口径）：
- IP 只是路由参考，不是身份证明——身份由用户/设备令牌与签名提供；
- 没有配置地理库时，IP 信号不产出区域（unknown），不猜；
- 审计只存脱敏区域判断、策略版本、选中区域与 Fallback 原因；
  原始 IP、完整请求内容、模型密钥一律不进普通日志。
"""

from __future__ import annotations

from enum import Enum
from typing import Callable, Mapping

from pydantic import BaseModel, ConfigDict, Field

from senta.core.errors import PermissionDeniedError
from senta.core.hashing import stable_hash
from senta.governance.audit import AuditLog
from senta.isolation.context import RequestContext
from senta.storage.base import DocumentRepository


class Region(str, Enum):
    MAINLAND_CN = "mainland_cn"
    HONG_KONG_MACAU_TW = "hong_kong_macau_tw"
    OVERSEA = "oversea"
    UNKNOWN = "unknown"


# 路由原则（需求文档第三节原文口径）
_REGION_PREFERENCE = {
    Region.MAINLAND_CN: (Region.MAINLAND_CN,),
    Region.HONG_KONG_MACAU_TW: (Region.MAINLAND_CN, Region.HONG_KONG_MACAU_TW),
    Region.OVERSEA: (Region.OVERSEA,),
    Region.UNKNOWN: (),  # unknown 不猜：走安全默认
}

# 安全默认区域序（unknown 时的降险选择：国内优先，且受策略白名单约束）
SAFE_DEFAULT_ORDER = (Region.MAINLAND_CN, Region.HONG_KONG_MACAU_TW, Region.OVERSEA)


class RegionResolution(BaseModel):
    """区域判断结果。ip_hash 只存脱敏哈希；raw IP 绝不进本对象。"""

    model_config = ConfigDict(use_enum_values=True)

    region: Region = Region.UNKNOWN
    basis: str = "default"          # 哪个信号定的：user_choice/tenant_config/ip_geo/policy_default
    ip_hash: str = ""               # 脱敏 IP 哈希（SHA-256 前 16 位；原值不落库）
    ip_used_as_reference: bool = False
    policy_version: str = ""
    reasons: list[str] = Field(default_factory=list)

    def audit_payload(self) -> dict:
        region = self.region.value if hasattr(self.region, "value") else str(self.region)
        return {
            "region": region,
            "basis": self.basis,
            "ip_hash": self.ip_hash,
            "ip_used_as_reference": self.ip_used_as_reference,
            "reasons": self.reasons,
        }


# 地理查询协议：IP → Region。未配置 = 不猜（unknown）。
GeoLookup = Callable[[str], str]


class RegionResolver:
    """综合信号定区域：用户明确选择 > 用户/租户区域配置 > 脱敏 IP 参考 > unknown。

    IP 只作参考：即便 IP 指向某区域，用户显式选择与合规策略仍可覆盖；
    unknown 时不猜测，交给 NetworkPolicy 走安全默认。
    """

    VERSION = "1.0.0"

    def __init__(self, geo_lookup: GeoLookup | None = None) -> None:
        self._geo = geo_lookup

    def resolve(
        self,
        *,
        user_choice: str = "",
        tenant_region: str = "",
        ip: str = "",
        compliance_allows_user_choice: bool = True,
    ) -> RegionResolution:
        resolution = RegionResolution(policy_version=self.VERSION)
        # 1) 用户明确选择（仅租户合规策略允许时生效）
        if user_choice:
            try:
                choice = Region(user_choice)
            except ValueError:
                resolution.reasons.append(f"忽略非法区域选择: {user_choice}")
            else:
                if compliance_allows_user_choice:
                    resolution.region = choice
                    resolution.basis = "user_choice"
                    resolution.reasons.append("用户显式选择且合规策略允许")
                    return resolution
                resolution.reasons.append("用户显式选择被合规策略拒绝：回退配置/IP")
        # 2) 用户/租户区域配置
        if tenant_region:
            try:
                resolution.region = Region(tenant_region)
                resolution.basis = "tenant_config"
                resolution.reasons.append("按用户/租户区域配置")
                return resolution
            except ValueError:
                resolution.reasons.append(f"忽略非法区域配置: {tenant_region}")
        # 3) 脱敏 IP 参考（仅作参考，不单独定论）
        if ip and self._geo is not None:
            ip_hash = stable_hash({"ip": ip})[:16]
            resolution.ip_hash = ip_hash
            resolution.ip_used_as_reference = True
            try:
                hinted = Region(str(self._geo(ip)))
            except ValueError:
                resolution.reasons.append("IP 地理查询返回无法识别区域：按 unknown 处理")
            else:
                if hinted == Region.UNKNOWN:
                    # geo 明确 unknown（库未命中，2.0.0 SDA-GOV-009）：不猜，
                    # 落到安全默认（basis=policy_default），与无库行为一致
                    resolution.reasons.append(
                        "IP 地理库未命中（unknown）：不猜，按安全默认策略路由")
                else:
                    resolution.region = hinted
                    resolution.basis = "ip_geo_reference"
                    resolution.reasons.append("IP 地理库参考判断（非身份依据）")
                    return resolution
        # 4) 安全默认：不猜
        resolution.region = Region.UNKNOWN
        resolution.basis = "policy_default"
        resolution.reasons.append("无可用区域信号：unknown，按安全默认策略路由")
        return resolution


class NetworkPolicy(BaseModel):
    """区域网络策略（五项配置）。"""

    model_config = ConfigDict(use_enum_values=True)

    allowed_model_regions: tuple[str, ...] = ()
    deny_model_regions: tuple[str, ...] = ()
    prefer_model_regions: tuple[str, ...] = ()
    cross_region_fallback: bool = False
    sensitive_data_cross_region_policy: str = "deny"   # deny | allow_with_audit
    policy_version: str = "1.0.0"

    def check_model_region(self, region: str) -> bool:
        if region in self.deny_model_regions:
            return False
        if self.allowed_model_regions and region not in self.allowed_model_regions:
            return False
        return True

    def cross_region_allowed(self, sensitive: bool) -> bool:
        if not sensitive:
            return self.cross_region_fallback
        return self.sensitive_data_cross_region_policy == "allow_with_audit"


class RouteVerdict(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    allowed: bool
    region: str
    reason: str = ""
    fallback_used: bool = False
    audited: bool = False


class RegionalModelRouter:
    """按区域标签挑模型链：偏好区 → 允许区（按用户区域序）→ 跨区 Fallback（需策略允许）。

    competition Profile：只允许配置的模型池（由调用方把 pool 作为 allowed 传入）。
    """

    VERSION = "1.0.0"

    def __init__(self, model_regions: Mapping[str, str] | None = None,
                 policy: NetworkPolicy | None = None) -> None:
        # model_regions: 适配器注册名 → 区域标签（来自配置，不进密钥）
        self._model_regions = dict(model_regions or {})
        self._policy = policy or NetworkPolicy()

    @property
    def policy(self) -> NetworkPolicy:
        return self._policy

    def region_of(self, adapter: str) -> str:
        return self._model_regions.get(adapter, str(Region.UNKNOWN))

    def order_adapters(self, resolution: RegionResolution, adapters: list[str],
                       sensitive: bool = False) -> tuple[list[str], list[str]]:
        """返回 (排序后的适配器链, 每项的放行理由)。

        规则：
        1. deny 区一律剔除；
        2. prefer 区优先；
        3. 其余按用户区域偏好序（unknown → 安全默认序）；
        4. 允许区外的候选仅在 cross_region_fallback 允许时垫底，且记录 fallback 原因。
        """
        reasons: list[str] = []
        user_region = resolution.region if isinstance(resolution.region, Region) \
            else Region(str(resolution.region))
        pref_order = _REGION_PREFERENCE.get(user_region, SAFE_DEFAULT_ORDER)
        if user_region == Region.UNKNOWN:
            pref_order = SAFE_DEFAULT_ORDER
            reasons.append("区域 unknown：按安全默认序（mainland_cn 优先）")

        preferred, normal, fallback = [], [], []
        for adapter in adapters:
            region = self.region_of(adapter)
            if not self._policy.check_model_region(region):
                reasons.append(f"剔除 {adapter}：区域 {region} 不在允许范围")
                continue
            if region in self._policy.prefer_model_regions:
                preferred.append(adapter)
            elif region in pref_order:
                normal.append(adapter)
            else:
                fallback.append(adapter)
        # 组内按偏好序稳定排序（unknown → 安全默认序，国内优先）
        preferred.sort(key=lambda a: self._policy.prefer_model_regions.index(
            self.region_of(a)))
        normal.sort(key=lambda a: pref_order.index(self.region_of(a)))
        ordered = preferred + normal
        if fallback:
            if self._policy.cross_region_allowed(sensitive):
                ordered += fallback
                reasons.append(
                    f"跨区域 Fallback 启用（sensitive={sensitive}）："
                    f"{len(fallback)} 个区域外候选垫底，需审计")
            else:
                reasons.append(
                    f"跨区域 Fallback 关闭（sensitive={sensitive}）："
                    f"剔除 {len(fallback)} 个区域外候选")
        return ordered, reasons

    def check_adapter(self, adapter: str, resolution: RegionResolution,
                      sensitive: bool = False) -> RouteVerdict:
        """单适配器放行判定（禁止跨区域模型被拒绝 / Fallback 有审计的两个落点）。"""
        region = self.region_of(adapter)
        if region in self._policy.deny_model_regions:
            return RouteVerdict(allowed=False, region=region,
                                reason=f"区域 {region} 在 deny 清单")
        if self._policy.allowed_model_regions and region not in self._policy.allowed_model_regions:
            return RouteVerdict(allowed=False, region=region,
                                reason=f"区域 {region} 不在 allowed 清单")
        user_region = resolution.region if isinstance(resolution.region, Region) \
            else Region(str(resolution.region))
        if user_region != Region.UNKNOWN and region != user_region:
            if self._policy.cross_region_allowed(sensitive):
                return RouteVerdict(allowed=True, region=region,
                                    reason=f"跨区域调用已授权（sensitive={sensitive}）",
                                    fallback_used=True, audited=True)
            return RouteVerdict(allowed=False, region=region,
                                reason="跨区域调用未授权（策略关闭）")
        return RouteVerdict(allowed=True, region=region, reason="区域匹配")


class RegionAuditLog:
    """区域路由审计：只记脱敏判断、策略版本、选中区域、Fallback 原因。"""

    KIND = "region_route_decision"

    def __init__(self, docs: DocumentRepository, audit: AuditLog) -> None:
        self._docs = docs
        self._audit = audit

    def record(self, context: RequestContext, resolution: RegionResolution,
               selected_region: str, adapter: str, fallback_reason: str = "",
               policy: NetworkPolicy | None = None) -> None:
        version = (policy or NetworkPolicy()).policy_version
        payload = {
            **context.audit_payload(),
            "region_resolution": resolution.audit_payload(),
            "selected_region": selected_region,
            "adapter": adapter,
            "fallback_reason": fallback_reason,
            "policy_version": version,
        }
        # 防御性自检：审计载荷不得包含原始 IP 或密钥形态字段
        self._assert_no_secrets(payload)
        self._audit.record(
            "region.route_decided", actor=context.identity_id or context.user_id,
            entity_type="region_decision", entity_id=adapter, payload=payload,
        )

    @staticmethod
    def _assert_no_secrets(payload: dict) -> None:
        banned = ("ip", "api_key", "secret", "token", "authorization", "password")
        for key in payload:
            low = key.lower()
            for word in banned:
                if word in low and low != "ip_hash":
                    raise PermissionDeniedError(
                        f"审计载荷含敏感字段: {key}",
                        details={"reason": "audit_payload_rejected"},
                        message_key="security.capability_denied",
                    )
