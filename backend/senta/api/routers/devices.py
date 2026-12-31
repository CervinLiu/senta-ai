"""硬件 Device API（SDA-CON-003）：设备列表/状态/连接/读数/指令/历史。

治理语义：
- 指令经 ToolInvoker 治理链（权限/确认门/超时/重试/幂等/回执），与连接器调用完全同构；
- 读数 LOW 风险免确认，但落 device_reading 可查，非 ok 质量落审计；
- 比赛串口/传感器具体映射归 CMP-004：本 API 只暴露通用设备面。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import ok, require_api_key

router = APIRouter(prefix="/devices", dependencies=[Depends(require_api_key)])


def get_bridge(request: Request):
    return request.app.state.hardware


@router.get("")
def list_devices(request: Request):
    bridge = get_bridge(request)
    return ok([d.to_dict() for d in bridge.list_devices()], request)


@router.get("/{device_id}")
def get_device(request: Request, device_id: str):
    bridge = get_bridge(request)
    return ok(bridge.get_device(device_id).to_dict(), request)


@router.post("/{device_id}/connect")
def connect_device(request: Request, device_id: str):
    bridge = get_bridge(request)
    return ok(bridge.connect(device_id).to_dict(), request)


@router.post("/{device_id}/disconnect")
def disconnect_device(request: Request, device_id: str):
    bridge = get_bridge(request)
    return ok(bridge.disconnect(device_id).to_dict(), request)


@router.post("/{device_id}/read")
def read_device(request: Request, device_id: str, body: dict):
    bridge = get_bridge(request)
    metric = body.get("metric", "")
    if not metric:
        from senta.core.errors import ValidationError

        raise ValidationError("metric 不能为空")
    return ok(bridge.read(device_id, metric).to_dict(), request)


@router.post("/{device_id}/command")
def command_device(request: Request, device_id: str, body: dict):
    bridge = get_bridge(request)
    command = bridge.command(
        device_id,
        body.get("action", ""),
        body.get("params", {}),
        scopes=body.get("scopes", []),
        approved=bool(body.get("approved", False)),
        idempotency_key=body.get("idempotency_key"),
    )
    return ok(command.to_dict(), request)


@router.get("/{device_id}/readings")
def list_readings(request: Request, device_id: str, limit: int = 50):
    bridge = get_bridge(request)
    return ok([r.to_dict() for r in bridge.readings(device_id, limit=limit)],
              request)


@router.get("/{device_id}/commands")
def list_commands(request: Request, device_id: str, limit: int = 50):
    bridge = get_bridge(request)
    return ok([c.to_dict() for c in bridge.commands(device_id, limit=limit)],
              request)
