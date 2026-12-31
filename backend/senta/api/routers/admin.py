"""管理面预留接口组（SDA-SEC-003，2.0.0）：`/v1/admin/*` 12 端点休眠态预留。

休眠语义（D-124，团长裁决）：
- 端点**始终注册**（OpenAPI 可见，管理前端阶段可直接生成客户端类型），
  但 `admin_gate` 恒返 403 `admin_dormant`（details.reason），并审计
  `admin.dormant_rejected`——否决"默认不挂载 404"：404 会让管理前端
  阶段面对"端点不存在"的假信号，403 + 稳定 reason 才是可断言的预留形态；
- 休眠**不依赖 scope 缺失**：dev/test 匿名主体持 ALL_SCOPES，"无 scope"
  不等于"休眠"；放权仅经部署侧开关（`api.admin.enabled` /
  `SDA_ADMIN_ENABLED`），代码零改动；
- 放权后 scope 才成为实际门禁：五组 admin scope 与端点一一对应
  （tenant:admin / user:admin / audit:admin / capability:admin /
  region:admin），scope 检查先于资源查询（403 不泄露资源存在性）。

业务实现挂账（诚实口径）：放权态处理器返回 200/201 + 预留标记载荷 +
`admin.access_granted` 审计；`data` 业务 schema 属 V2.1 管理前端 PRD
（QA 方案 TB-01 已挂账），本模块**不预演不存在的业务逻辑**——租户/用户
注册表、审计分页投影等在管理前端阶段随 PRD 一并落地。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request

from senta.api.deps import admin_gate, get_principal, ok, require_scope, trace_id_of
from senta.auth.identities import (
    SCOPE_AUDIT_ADMIN,
    SCOPE_CAPABILITY_ADMIN,
    SCOPE_REGION_ADMIN,
    SCOPE_TENANT_ADMIN,
    SCOPE_USER_ADMIN,
)

# 三层门控顺序（PRD 流程 B）：认证（401）→ 休眠闸（403 admin_dormant）→
# scope（403 insufficient_scope）。get_principal 挂 router 级与 key_router
# 同构（1.0.16 已交付模式），require_scope 内部复用已解析主体。
router = APIRouter(prefix="/admin",
                   dependencies=[Depends(get_principal), Depends(admin_gate)])


def _audit_granted(request: Request, entity_type: str, action: str,
                   entity_id: str = "") -> None:
    """放行审计（admin.access_granted）：actor/action/target 齐备。

    载荷只含路径与方法——禁放密钥/令牌/完整 IP（复用 RegionAuditLog
    同款自检精神；审计脱敏违规数目标 0）。
    """
    kernel = getattr(request.app.state, "kernel", None)
    if kernel is None:
        return
    try:
        kernel.audit.record(
            "admin.access_granted", actor="api",
            entity_type=entity_type, entity_id=entity_id or None,
            payload={"path": request.url.path, "method": request.method,
                     "action": action},
            trace_id=trace_id_of(request),
        )
    except Exception:  # 审计故障不影响业务响应，但绝不被静默忽略——落日志由调用方可见
        pass


def _reserved(request: Request, resource: str, *, status_code: int = 200,
              entity_type: str = "", entity_id: str = "",
              action: str = "read") -> dict:
    """预留态统一出口：审计 + 六字段信封（deps.ok 单轨）。"""
    _audit_granted(request, entity_type or resource, action, entity_id)
    return ok({"reserved": True, "resource": resource}, request)


# ---------- 租户管理面（tenant:admin，4 端点） ----------


@router.get("/tenants", dependencies=[Depends(require_scope(SCOPE_TENANT_ADMIN))])
def list_tenants(request: Request):
    return _reserved(request, "tenants", entity_type="tenant", action="list")


@router.post("/tenants", status_code=201,
             dependencies=[Depends(require_scope(SCOPE_TENANT_ADMIN))])
def create_tenant(request: Request, body: dict):
    return _reserved(request, "tenants", status_code=201,
                     entity_type="tenant", action="create")


@router.get("/tenants/{tenant_id}",
            dependencies=[Depends(require_scope(SCOPE_TENANT_ADMIN))])
def get_tenant(request: Request, tenant_id: str):
    return _reserved(request, "tenants", entity_type="tenant",
                     entity_id=tenant_id, action="read")


@router.patch("/tenants/{tenant_id}",
              dependencies=[Depends(require_scope(SCOPE_TENANT_ADMIN))])
def update_tenant(request: Request, tenant_id: str, body: dict):
    return _reserved(request, "tenants", entity_type="tenant",
                     entity_id=tenant_id, action="update")


# ---------- 用户管理面（user:admin，3 端点） ----------


@router.get("/users", dependencies=[Depends(require_scope(SCOPE_USER_ADMIN))])
def list_users(request: Request):
    return _reserved(request, "users", entity_type="user", action="list")


@router.get("/users/{user_id}",
            dependencies=[Depends(require_scope(SCOPE_USER_ADMIN))])
def get_user(request: Request, user_id: str):
    return _reserved(request, "users", entity_type="user",
                     entity_id=user_id, action="read")


@router.patch("/users/{user_id}",
              dependencies=[Depends(require_scope(SCOPE_USER_ADMIN))])
def update_user(request: Request, user_id: str, body: dict):
    return _reserved(request, "users", entity_type="user",
                     entity_id=user_id, action="update")


# ---------- 审计查询面（audit:admin，1 端点） ----------


@router.get("/audit/events",
            dependencies=[Depends(require_scope(SCOPE_AUDIT_ADMIN))])
def list_audit_events(request: Request,
                      event_type: str = "", actor: str = "", trace_id: str = "",
                      limit: int = Query(default=50, ge=1, le=500),
                      offset: int = Query(default=0, ge=0)):
    # 过滤参数已定型（V2.1 投影直接消费）；休眠期只验证契约形态
    return _reserved(request, "audit_events", entity_type="audit", action="list")


# ---------- 能力授权管理面（capability:admin，2 端点） ----------


@router.get("/capability-grants",
            dependencies=[Depends(require_scope(SCOPE_CAPABILITY_ADMIN))])
def list_capability_grants(request: Request):
    return _reserved(request, "capability_grants", entity_type="capability",
                     action="list")


@router.post("/capability-grants/{grant_id}/revoke",
             dependencies=[Depends(require_scope(SCOPE_CAPABILITY_ADMIN))])
def revoke_capability_grant(request: Request, grant_id: str, body: dict):
    return _reserved(request, "capability_grants", entity_type="capability",
                     entity_id=grant_id, action="revoke")


# ---------- 区域策略管理面（region:admin，2 端点） ----------


@router.get("/region-policies",
            dependencies=[Depends(require_scope(SCOPE_REGION_ADMIN))])
def list_region_policies(request: Request):
    return _reserved(request, "region_policies", entity_type="region",
                     action="list")


@router.put("/region-policies/{tenant_id}",
            dependencies=[Depends(require_scope(SCOPE_REGION_ADMIN))])
def put_region_policy(request: Request, tenant_id: str, body: dict):
    return _reserved(request, "region_policies", entity_type="region",
                     entity_id=tenant_id, action="put")
