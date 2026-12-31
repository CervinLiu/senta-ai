"""API 依赖与公共响应封装。"""

from __future__ import annotations

from typing import Any

from fastapi import Depends, Header, HTTPException, Request

from senta.core.errors import (
    AuthenticationError,
    InsufficientScopeError,
    SDAError,
    error_envelope,
)
from senta.core.events import new_trace_id
from senta.kernel import SdaKernel


def get_kernel(request: Request) -> SdaKernel:
    return request.app.state.kernel


def get_tenant(request: Request) -> str:
    """租户解析（SDA-DATA-003）：已认证主体优先，否则读请求头。

    托管 API Key 与 Bearer 令牌携带不可伪造的 tenant_id；验证后不得再让
    X-Tenant-Id 覆盖它。部署主密钥在认证前从请求头取得租户，以保留既有
    多租户运维兼容性。
    """
    principal = getattr(request.state, "principal", None)
    principal_tenant = getattr(principal, "tenant_id", "") if principal is not None else ""
    if principal_tenant:
        return principal_tenant
    header = request.app.state.config.get("api", {}).get("tenant_header", "X-Tenant-Id")
    return request.headers.get(header) or "default"


def ensure_project_tenant(request: Request, project) -> None:
    """跨租户访问即拒（SDA-DATA-003 / D-080）：403 且不泄露资源是否存在。

    沿实体归属链强制：凡能解析到 project 的端点（决策/计划/证据/画像/审议/
    微调/自动化/备份…）在动业务前先过此闸。调用方忘记校验 = 数据裸奔，
    因此这里做成唯一收口点，各路由不得自行复制判断逻辑。
    """
    from senta.core.errors import PermissionDeniedError

    if project is not None and project.tenant_id != get_tenant(request):
        raise PermissionDeniedError(
            "资源不属于当前租户",
            details={"reason": "cross_tenant"},
            message_key="security.cross_tenant",
        )


# ---------- 认证主体（SDA-SEC-001，1.0.16） ----------


def _auth_material(request: Request) -> bool:
    """部署是否装配了任一认证材料（旧式 api_key / 托管密钥 / 令牌密钥）。"""
    state = request.app.state
    if state.config.get("api", {}).get("api_key", ""):
        return True
    manager = getattr(state, "key_manager", None)
    if manager is not None:
        try:
            if manager.docs.list("api_key", limit=1):
                return True
        except Exception:
            pass
    return bool(state.config.get("auth", {}).get("token_secret", ""))


def get_principal(
    request: Request,
    x_api_key: str = Header(default=""),
    authorization: str = Header(default=""),
):
    """解析认证主体：API Key 或 Bearer 短期令牌；生产无材料一律拒绝。

    - 出示凭据 → 验证（失败计限速，恒定 401，不区分"键不存在"与"键错误"）；
    - 无凭据 + 无材料 → 仅 test/dev/competition 开发态匿名；
      production fail-closed，绝不降级为匿名读写；
    - 无凭据 + 有材料 → 401（生产不会因为"忘了带头"而放行）。
    """
    from senta.auth.identities import ALL_SCOPES, ANONYMOUS_PRINCIPAL, Principal
    from senta.auth.identities import IdentityType
    from senta.auth.redaction import redact

    state = request.app.state
    limiter = getattr(state, "failed_auth_limiter", None)
    subject = f"auth:{request.client.host if request.client else 'anonymous'}"
    if limiter is not None:
        verdict = limiter.check(subject)
        if verdict.locked:
            raise AuthenticationError(
                "认证失败次数过多，暂时锁定",
                details={"retry_after_seconds": verdict.retry_after_seconds},
                message_key="security.auth_locked",
            )

    principal = None
    if x_api_key:
        # 旧式部署主钥（配置级）与托管密钥（哈希级）双通道
        expected = state.config.get("api", {}).get("api_key", "")
        if expected and x_api_key == expected:
            principal = Principal(
                identity_type=IdentityType.SERVICE, identity_id="deployment",
                tenant_id=get_tenant(request), scopes=frozenset(ALL_SCOPES),
                key_id="config",
            )
        elif getattr(state, "key_manager", None) is not None:
            principal = state.key_manager.verify(x_api_key)
    elif authorization.lower().startswith("bearer "):
        token_service = getattr(state, "token_service", None)
        if token_service is None:
            raise AuthenticationError("服务端未装配令牌签发能力")
        principal = token_service.verify_access(authorization[7:].strip())

    if principal is None:
        if x_api_key or authorization:
            if limiter is not None:
                limiter.record_failure(subject)
            raise AuthenticationError("认证失败", message_key="error.unauthorized")
        if _auth_material(request):
            raise AuthenticationError("缺少认证凭据", message_key="security.missing_credentials")
        profile = state.config.get("profile", "")
        if profile == "production":
            raise AuthenticationError(
                "生产环境未装配认证材料，拒绝匿名访问",
                message_key="security.missing_credentials",
            )
        else:
            principal = ANONYMOUS_PRINCIPAL
    if limiter is not None:
        limiter.record_success(subject)
    request.state.principal = principal
    return principal


def require_scope(scope: str):
    """scope 强制依赖：已认证但范围不足 → 403 insufficient_scope（管理/普通面分离）。"""

    def _dependency(request: Request, x_api_key: str = Header(default=""),
                    authorization: str = Header(default="")):
        principal = get_principal(request, x_api_key, authorization)
        if not principal.has_scope(scope):
            raise InsufficientScopeError(
                "权限范围不足",
                details={"required_scope": scope, "granted": sorted(principal.scopes)},
                message_key="error.insufficient_scope",
            )
        return principal

    return _dependency


# ---------- 管理面休眠闸（SDA-SEC-003，2.0.0） ----------


def admin_gate(request: Request):
    """管理面休眠闸：开关关 → 403 admin_dormant（先于 scope 检查）。

    休眠态与 scope 缺失**解耦**（D-124）：dev/test 匿名主体持 ALL_SCOPES，
    "无 scope"不等于"休眠"——门控必须靠部署侧开关
    （`api.admin.enabled` / `SDA_ADMIN_ENABLED`，默认关）。放权只改部署
    配置、代码路径不变；管理前端阶段（V2.1）才启动放权。

    休眠拦截也审计（admin.dormant_rejected）——拒绝路径与放行路径同权留痕。
    """
    if not getattr(request.app.state, "admin_enabled", False):
        from senta.core.errors import PermissionDeniedError

        kernel = getattr(request.app.state, "kernel", None)
        if kernel is not None:
            try:
                kernel.audit.record(
                    "admin.dormant_rejected", actor="api",
                    payload={"path": request.url.path, "method": request.method},
                    trace_id=trace_id_of(request),
                )
            except Exception:  # 审计故障不得吞掉拒绝本身
                pass
        raise PermissionDeniedError(
            "管理面休眠中：尚未放权",
            details={"reason": "admin_dormant"},
            message_key="error.admin_dormant",
        )
    return True


def require_api_key(
    request: Request,
    x_api_key: str = Header(default=""),
    authorization: str = Header(default=""),
):
    """普通业务面统一主体认证与最小读写 scope 门。

    历史实现只比较 config.api_key，导致由 ``/auth/keys`` 签发的托管密钥和
    ``/auth/token`` 签发的 Bearer 令牌能访问认证管理面、却被业务面错误拒绝。
    此处必须复用 get_principal，确保三种凭据获得同一 tenant_id、撤销与过期
    语义；写方法另要求 sda:write，读取要求 sda:read。
    """
    principal = get_principal(request, x_api_key, authorization)
    required_scope = "sda:read" if request.method.upper() in {"GET", "HEAD", "OPTIONS"} else "sda:write"
    if not principal.has_scope(required_scope):
        raise InsufficientScopeError(
            "权限范围不足",
            details={"required_scope": required_scope, "granted": sorted(principal.scopes)},
            message_key="error.insufficient_scope",
        )
    return principal


def trace_id_of(request: Request) -> str:
    return getattr(request.state, "trace_id", None) or new_trace_id()


def request_id_of(request: Request) -> str:
    """请求 ID 读取（与 trace_id_of 同源注入，见 trace_middleware）。

    2.0.0（D-117）：六字段信封的第二个链路标识。缺省空串而非新生成——
    中间件恒注入，空串只可能出现在绕过中间件的直接调用（测试/内部），
    此时不得伪装成"有链路"。
    """
    return getattr(request.state, "request_id", "") or ""


# ---------- 响应信封（SDA-API-002，2.0.0：单轨六字段） ----------

# 信封世代标识：URL 前缀 /v1 与 /v2 同时支持，世代按实际路径返回。
API_VERSION = "v1"


def api_version_of(request: Request) -> str:
    """根据已挂载 API 路径取得信封版本，未知路径保持兼容默认 v1。"""
    path = request.url.path
    for version in ("v2", "v1"):
        if path == f"/{version}" or path.startswith(f"/{version}/"):
            return version
    return API_VERSION


def ok(data: Any, request: Request) -> dict:
    """成功响应信封（六字段单轨，D-117）。

    2.0.0 起全端点统一：不再有旧四字段 {schema_version, trace_id, status, data}。
    签名从 trace_id 改为 request——trace_id 与 request_id 在 request.state 上
    同源注入（trace_middleware），单点读取避免调用方漏传其一。

    破坏性变更：1.x 客户端按 data 键读取不受影响；按 schema_version/status
    解析的客户端必须迁移（无外部消费者，见 CHANGELOG 2.0.0）。
    """
    return {
        "ok": True,
        "data": data,
        "error": None,
        "trace_id": trace_id_of(request),
        "request_id": request_id_of(request),
        "api_version": api_version_of(request),
    }


# ---------- 隔离上下文（SDA-ISO-001，1.0.17） ----------


def get_request_context(request: Request, principal=Depends(get_principal)):
    """八维请求上下文：租户头 + 用户头 + 认证主体归因。

    X-User-Id 缺省回退 principal.identity_id——数据归属至少可归因到调用主体，
    不允许构造"无归属"上下文（见 context_from_headers）。
    """
    from senta.isolation import context_from_headers

    from senta.auth.identities import IdentityType
    from senta.core.errors import PermissionDeniedError

    user_header = request.app.state.config.get("isolation", {}).get("user_header", "X-User-Id")
    supplied_user = (request.headers.get(user_header) or "").strip()
    # 终端用户密钥/令牌的 identity_id 就是其数据归属；不得由可伪造请求头
    # 改成另一个用户。服务主体保留 X-User-Id，供受信后端把匿名会话映射进 SDA。
    if principal.identity_type == IdentityType.USER:
        principal_user = principal.identity_id.rsplit(":", 1)[-1].strip()
        if supplied_user and supplied_user != principal_user:
            raise PermissionDeniedError(
                "用户归属与已认证主体不一致",
                details={"reason": "user_identity_mismatch"},
                message_key="security.cross_user",
            )
    context = context_from_headers(
        request.headers,
        identity_id=principal.identity_id,
        tenant_id=get_tenant(request),
        user_header=user_header,
    )
    request.state.context = context
    return context


def get_task_runtime(request: Request):
    return request.app.state.task_runtime


def get_projection_service(request: Request):
    return request.app.state.projection


def get_classification_service(request: Request):
    return request.app.state.classification


def get_capability_broker(request: Request):
    return request.app.state.capability_broker


def get_region_router(request: Request):
    return request.app.state.regional_router


def get_region_resolver(request: Request):
    return request.app.state.region_resolver


def get_region_audit(request: Request):
    return request.app.state.region_audit


def get_region_policy(request: Request):
    return request.app.state.region_policy


def sda_http_error(exc: SDAError) -> HTTPException:
    status_map = {
        "validation_error": 400,
        "not_found": 404,
        "conflict": 409,
        "permission_denied": 403,
        "high_risk_blocked": 403,
        "budget_exceeded": 429,
        "model_unavailable": 503,
        "device_unavailable": 503,
    }
    status = status_map.get(exc.code, 400)
    return HTTPException(status_code=status, detail=exc.to_envelope())
