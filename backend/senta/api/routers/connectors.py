"""连接器 API：列出能力（不泄露密钥）与调用（经权限/确认门）。

调用留痕（SDA-CON-004）：invoke/compensate 一律落审计（connector_id/状态/尝试次数/幂等重放），
连接器是外部副作用的出口，审计不可缺位。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import get_kernel, ok, require_api_key

router = APIRouter(dependencies=[Depends(require_api_key)])


@router.get("/connectors")
def list_connectors(request: Request):
    registry = request.app.state.registry
    return ok({"connectors": registry.list_capabilities()}, request)


@router.post("/connectors/{connector_id}/invoke")
def invoke_connector(request: Request, connector_id: str, body: dict):
    kernel = get_kernel(request)
    invoker = request.app.state.invoker
    receipt = invoker.invoke(
        connector_id,
        body.get("payload", {}),
        scopes=body.get("scopes", []),
        approved=bool(body.get("approved", False)),
        idempotency_key=body.get("idempotency_key"),
    )
    kernel.audit.record(
        "connector.invoked", actor="user:api",
        entity_type="connector", entity_id=connector_id,
        payload={
            "status": receipt.get("status"),
            "attempts": receipt.get("attempts"),
            "idempotent_replay": receipt.get("idempotent_replay", False),
            "scopes": body.get("scopes", []),
        },
    )
    return ok(receipt, request)


@router.post("/connectors/{connector_id}/compensate")
def compensate(request: Request, connector_id: str, body: dict):
    kernel = get_kernel(request)
    invoker = request.app.state.invoker
    result = invoker.compensate(connector_id, body.get("receipt", {}))
    kernel.audit.record(
        "connector.compensated", actor="user:api",
        entity_type="connector", entity_id=connector_id,
        payload={"status": result.get("status")},
    )
    return ok(result, request)
