"""设备入网 API（SDA-SEC-002，1.0.16）：申请/配对码/审批/心跳/状态/轮换/撤销/恢复。

认证语义：
- 申请创建与状态查询：任意已认证主体（设备 bootstrap 入口，按租户隔离）；
- 审批/拒绝：enrollment:admin scope（管理面与普通面分离）；
- 心跳：设备三因子认证（Ed25519 签名 + 时间戳窗口 + nonce 防重放），不经 API Key；
- 轮换/撤销/恢复：device:admin scope + 同租户（跨租户 403 不泄露存在性）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, Request

from senta.api.deps import get_principal, get_tenant, ok, require_scope
from senta.core.errors import PermissionDeniedError

router = APIRouter(prefix="/enrollment", dependencies=[Depends(get_principal)])


def get_service(request: Request):
    return request.app.state.enrollment


def _same_tenant(principal, resource_tenant_id: str) -> None:
    if resource_tenant_id != principal.tenant_id:
        raise PermissionDeniedError(
            "资源不属于当前租户",
            details={"resource_tenant": resource_tenant_id},
        )


@router.post("/requests")
def create_request(request: Request, body: dict):
    service = get_service(request)
    principal = request.state.principal
    tenant_id = get_tenant(request) or principal.tenant_id
    ttl = int(request.app.state.config.get("auth", {}).get("pairing_ttl_seconds", 900))
    enrollment, pairing_code = service.create_request(
        device_name=body.get("device_name", ""),
        public_key=body.get("public_key", ""),
        tenant_id=tenant_id,
        device_kind=body.get("device_kind", "sensor"),
        capabilities=body.get("capabilities") or [],
        ttl_seconds=ttl,
        note=body.get("note", ""),
    )
    data = enrollment.to_dict()
    data["pairing_code"] = pairing_code  # 明文只此一刻返回；服务端只存哈希
    return ok(data, request)


@router.get("/requests/{request_id}")
def get_request(request: Request, request_id: str):
    service = get_service(request)
    enrollment = service.get_request(request_id)
    _same_tenant(request.state.principal, enrollment.tenant_id)
    return ok(enrollment.to_dict(), request)


@router.get("/requests", dependencies=[Depends(require_scope("enrollment:admin"))])
def list_requests(request: Request, status: str = ""):
    """租户内申请列表（管理面：enrollment:admin scope）。"""
    service = get_service(request)
    items = service.list_requests(request.state.principal.tenant_id, status=status)
    return ok([i.to_dict() for i in items], request)


@router.post("/requests/{request_id}/approve",
             dependencies=[Depends(require_scope("enrollment:admin"))])
def approve_request(request: Request, request_id: str, body: dict):
    service = get_service(request)
    principal = request.state.principal
    enrollment = service.get_request(request_id)
    _same_tenant(principal, enrollment.tenant_id)
    approved = service.approve(request_id, body.get("pairing_code", ""), principal.label)
    return ok(approved.to_dict(), request)


@router.post("/requests/{request_id}/reject",
             dependencies=[Depends(require_scope("enrollment:admin"))])
def reject_request(request: Request, request_id: str, body: dict):
    service = get_service(request)
    principal = request.state.principal
    enrollment = service.get_request(request_id)
    _same_tenant(principal, enrollment.tenant_id)
    rejected = service.reject(request_id, principal.label, body.get("reason", ""))
    return ok(rejected.to_dict(), request)


# ---------- 设备凭据面（与硬件 Device API 同 URL 空间，不同关注点） ----------

device_ops = APIRouter(prefix="/devices", dependencies=[Depends(get_principal)])

# 心跳独立路由：设备以签名认证，不强制 API Key（有材料也不挡——签名即身份）
heartbeat_ops = APIRouter(prefix="/devices")


@heartbeat_ops.post("/{device_id}/heartbeat")
def heartbeat(
    request: Request,
    device_id: str,
    body: dict,
    x_device_timestamp: int = Header(default=0),
    x_device_nonce: str = Header(default=""),
    x_device_signature: str = Header(default=""),
):
    """设备心跳：三因子认证（签名 + 时间戳窗口 + nonce 防重放）。"""
    service = get_service(request)
    credential = service.heartbeat(device_id, x_device_timestamp, x_device_nonce,
                                   x_device_signature)
    return ok(credential.to_dict(), request)


@device_ops.get("/{device_id}/status")
def device_status(request: Request, device_id: str):
    service = get_service(request)
    status = service.device_status(device_id)
    _same_tenant(request.state.principal, status["tenant_id"])
    return ok(status, request)


@device_ops.post("/{device_id}/rotate-key",
                 dependencies=[Depends(require_scope("device:admin"))])
def rotate_key(request: Request, device_id: str, body: dict):
    service = get_service(request)
    principal = request.state.principal
    credential = service.get_credential(device_id)
    _same_tenant(principal, credential.tenant_id)
    rotated = service.rotate_key(device_id, body.get("public_key", ""), principal.label)
    return ok(rotated.to_dict(), request)


@device_ops.post("/{device_id}/revoke",
                 dependencies=[Depends(require_scope("device:admin"))])
def revoke_device(request: Request, device_id: str, body: dict):
    service = get_service(request)
    principal = request.state.principal
    credential = service.get_credential(device_id)
    _same_tenant(principal, credential.tenant_id)
    revoked = service.revoke(device_id, principal.label, body.get("reason", "管理员撤销"))
    return ok(revoked.to_dict(), request)


@device_ops.post("/{device_id}/restore",
                 dependencies=[Depends(require_scope("device:admin"))])
def restore_device(request: Request, device_id: str, body: dict):
    service = get_service(request)
    principal = request.state.principal
    credential = service.get_credential(device_id)
    _same_tenant(principal, credential.tenant_id)
    restored = service.restore(device_id, principal.label)
    return ok(restored.to_dict(), request)


# 设备凭据面路由由 app.py 顶层挂载（/v1/devices/...，与硬件 Device API 同 URL 空间）：
#   device_ops   —— 状态/轮换/撤销/恢复（API Key 认证 + 同租户 + device:admin scope）
#   heartbeat_ops —— 心跳（设备三因子签名认证，不经 API Key）
# 不在此文件内 include_router：嵌套进 /enrollment 前缀会偏离既定 API 契约。
