"""硬件连接器与设备桥（SDA-CON-003）：设备注册、连接、读数与指令下发。

治理语义（与普通连接器同链，不另起一套）：
- 指令一律经 ToolInvoker 下发：权限范围 → 外部执行开关 → 风险确认门 → 超时/重试/幂等 → 回执；
- 读数直接经连接器读取（LOW 风险无确认门），落 device_reading 文档可查；
- mock 传输读数质量恒为 synthetic——演示数据绝不冒充真实传感器采集（同 D-065 精神）；
- 比赛具体串口/传感器映射归 CMP-004：核心只提供 register_device 通用入口。
"""

from __future__ import annotations

from typing import Protocol

from senta.connectors.invoker import ToolInvoker
from senta.connectors.registry import ConnectorRegistry
from senta.core.clock import utc_now
from senta.core.errors import DeviceUnavailableError, NotFoundError
from senta.core.hashing import stable_hash
from senta.domain.connector import ConnectorManifest, RiskLevel
from senta.domain.device import Device, DeviceCommand, DeviceReading, DeviceStatus


class HardwareConnector(Protocol):
    """硬件传输协议：真实串口/HTTP/GPIO 实现同一协议（需各自依赖与密钥）。"""

    name: str

    def connect(self, device: Device) -> bool:
        """建立连接；失败抛 DeviceUnavailableError。"""
        ...

    def disconnect(self, device: Device) -> bool:
        """断开连接。"""
        ...

    def read(self, device: Device, metric: str) -> DeviceReading:
        """读取一个指标；设备不可用抛 DeviceUnavailableError。"""
        ...

    def execute(self, device: Device, action: str, params: dict, timeout: int) -> dict:
        """执行指令（由 ToolInvoker 包裹调用，带治理链）。"""
        ...


# mock 设备基线：按设备 ID + 指标查表；未列出的设备按内容哈希兜底（仍确定性）
_MOCK_BASE = {
    "env-sensor-01": {"temperature": (23.5, 0.3), "humidity": (46.0, 1.5)},
    "distance-sensor-01": {"distance_cm": (120.0, 5.0)},
}


class MockHardwareConnector:
    """确定性模拟硬件传输（SDA-CON-003 离线交付）。

    - 读数 = 基线 + 步进 × 调用次数（同设备同指标同序列，演示可复现）；
    - fault 注入：offline/error → DeviceUnavailableError；degraded → quality=degraded；
    - mock 传输 quality 恒带 synthetic，不伪造真实采集。
    """

    name = "mock-hardware"

    def __init__(self) -> None:
        self._devices: dict[str, Device] = {}
        self._read_counts: dict[str, int] = {}
        self._states: dict[str, dict] = {}

    # ---------- 设备管理 ----------

    def add_device(self, device: Device) -> Device:
        self._devices[device.device_id] = device
        self._states.setdefault(device.device_id, {})
        return device

    def devices(self) -> list[Device]:
        return list(self._devices.values())

    def device(self, device_id: str) -> Device:
        device = self._devices.get(device_id)
        if device is None:
            raise NotFoundError(f"模拟连接器无此设备: {device_id}")
        return device

    # ---------- 协议实现 ----------

    def connect(self, device: Device) -> bool:
        self._raise_if_faulted(device, action="connect")
        device.status = DeviceStatus.ONLINE
        device.touch()
        return True

    def disconnect(self, device: Device) -> bool:
        device.status = DeviceStatus.OFFLINE
        device.touch()
        return True

    def read(self, device: Device, metric: str) -> DeviceReading:
        self._raise_if_faulted(device, action="read")
        if device.status != DeviceStatus.ONLINE:
            raise DeviceUnavailableError(
                f"设备未连接: {device.device_id}（先 connect）",
                details={"device_id": device.device_id},
            )
        if metric not in device.capabilities:
            raise NotFoundError(
                f"设备 {device.device_id} 不支持指标 {metric!r}，"
                f"已声明: {device.capabilities}"
            )
        key = f"{device.device_id}:{metric}"
        step = self._read_counts.get(key, 0) + 1
        self._read_counts[key] = step
        base, delta = _MOCK_BASE.get(device.device_id, {}).get(
            metric, self._fallback_base(device.device_id, metric)
        )
        quality = "degraded" if device.fault == "degraded" else "synthetic"
        return DeviceReading(
            reading_id=f"rd-{stable_hash(key + str(step))[:12]}",
            device_id=device.device_id,
            metric=metric,
            value=round(base + delta * step, 3),
            unit=self._unit_for(metric),
            quality=quality,
            timestamp=utc_now().isoformat(),
        )

    def execute(self, device: Device, action: str, params: dict, timeout: int) -> dict:
        self._raise_if_faulted(device, action="execute")
        state = self._states.setdefault(device.device_id, {})
        if action == "open_gate":
            state["gate"] = "open"
        elif action == "close_gate":
            state["gate"] = "closed"
        elif action == "set_display":
            state["display"] = str(params.get("text", ""))[:64]
        elif action == "set_recommendation":
            state["pointer"] = params.get("option_id")
            state["display"] = str(params.get("option_name", ""))[:64]
        elif action == "reset":
            state.clear()
        else:
            raise NotFoundError(
                f"设备 {device.device_id} 不支持指令 {action!r}"
            )
        return {"mock": True, "device_id": device.device_id,
                "action": action, "state": dict(state)}

    # ---------- 内部 ----------

    @staticmethod
    def _fallback_base(device_id: str, metric: str) -> tuple[float, float]:
        """未列名设备的确定性兜底基线：内容哈希取模，同设备同指标恒定。"""
        digest = stable_hash([device_id, metric])
        base = float(int(digest[:8], 16) % 1000) / 10.0
        return (base, 0.5)

    def _raise_if_faulted(self, device: Device, action: str) -> None:
        if device.fault == "offline":
            raise DeviceUnavailableError(
                f"设备离线（故障注入）: {device.device_id}",
                details={"device_id": device.device_id, "fault": device.fault, "action": action},
            )
        if device.fault == "error":
            raise DeviceUnavailableError(
                f"设备故障（故障注入）: {device.device_id}",
                details={"device_id": device.device_id, "fault": device.fault, "action": action},
            )

    @staticmethod
    def _unit_for(metric: str) -> str:
        return {"temperature": "°C", "humidity": "%",
                "distance_cm": "cm"}.get(metric, "")


class _DeviceCommandHandler:
    """把单设备的 execute 包成 ToolInvoker 可用的 handler（带补偿）。"""

    def __init__(self, connector: MockHardwareConnector, device_id: str) -> None:
        self._connector = connector
        self._device_id = device_id

    def __call__(self, payload: dict, timeout: int = 5) -> dict:
        return self._connector.execute(
            self._connector.device(self._device_id),
            payload.get("action", ""),
            payload.get("params", {}),
            timeout=timeout,
        )

    def compensate(self, receipt: dict) -> dict:
        device = self._connector.device(self._device_id)
        return self._connector.execute(device, "reset", {}, timeout=5)


def _device_manifest(device: Device) -> ConnectorManifest:
    """设备 → 连接器清单：治理声明从设备平移，id/名称带 hw- 前缀。"""
    return ConnectorManifest(
        connector_id=f"hw-{device.device_id}",
        name=f"设备 {device.name}",
        capabilities=list(device.capabilities),
        permission_scopes=list(device.permission_scopes),
        data_destination="internal_mock",
        timeout_seconds=int(device.connection.get("timeout_seconds", 5)),
        retry=1,
        idempotent=True,
        compensation={"action": "reset"},
        risk_level=RiskLevel(device.risk_level),
        provider="internal",
    )


class HardwareBridge:
    """设备桥：注册/连接/读数/指令 + 落库 + 审计。

    - 设备与指令落 docs（kind=device/device_command），读数额外落 device_reading；
    - 指令经 ToolInvoker（权限/确认/超时/重试/幂等/回执/补偿全部复用连接器治理链）；
    - 设备连接器注册进同一 ConnectorRegistry——`GET /v1/connectors` 可见硬件能力。
    """

    def __init__(
        self,
        kernel,
        registry: ConnectorRegistry | None = None,
        invoker: ToolInvoker | None = None,
        connector: HardwareConnector | None = None,
    ) -> None:
        self._kernel = kernel
        self._docs = kernel.docs
        self._registry = registry if registry is not None else ConnectorRegistry()
        self._invoker = invoker if invoker is not None else ToolInvoker(self._registry)
        self._connector = connector or MockHardwareConnector()
        # 活设备对象（运行时状态的唯一真相）：fault/status 等变更立即生效；
        # docs 是注册真相（重启后按注册恢复），两者经 _register/_save_device 同步
        self._live: dict[str, Device] = {}
        if isinstance(self._connector, MockHardwareConnector):
            for device in self._connector.devices():
                self._register(device)

    # ---------- 注册 ----------

    def register_device(self, device: Device) -> Device:
        """注册设备（落库 + 注册连接器清单）。重复注册同 ID 视为更新。"""
        if isinstance(self._connector, MockHardwareConnector):
            self._connector.add_device(device)
        return self._register(device)

    def _register(self, device: Device) -> Device:
        self._live[device.device_id] = device
        self._docs.save("device", device.device_id, None, device.to_dict())
        self._registry.register(
            _device_manifest(device), _DeviceCommandHandler(self._connector, device.device_id)
        )
        return device

    def _save_device(self, device: Device) -> None:
        """运行时状态回写 docs（注册真相 + 状态快照）。"""
        self._docs.save("device", device.device_id, None, device.to_dict())

    # ---------- 查询 ----------

    def list_devices(self) -> list[Device]:
        seen: dict[str, Device] = {}
        for device in self._live.values():
            seen[device.device_id] = device
        for d in self._docs.list("device", limit=200):
            device = Device.from_dict(d)
            seen.setdefault(device.device_id, device)
        return list(seen.values())

    def get_device(self, device_id: str) -> Device:
        live = self._live.get(device_id)
        if live is not None:
            return live
        try:
            device = Device.from_dict(
                self._docs.get_by_business_id("device", device_id)
            )
        except NotFoundError:
            raise NotFoundError(f"设备不存在: {device_id}") from None
        self._live[device_id] = device
        return device

    def readings(self, device_id: str, limit: int = 50) -> list[DeviceReading]:
        self.get_device(device_id)  # 不存在即 404
        docs = self._docs.list("device_reading", limit=max(limit * 5, 50))
        readings = [DeviceReading.from_dict(d) for d in docs
                    if d.get("device_id") == device_id]
        return readings[:limit]

    def commands(self, device_id: str, limit: int = 50) -> list[DeviceCommand]:
        self.get_device(device_id)
        docs = self._docs.list("device_command", limit=max(limit * 5, 50))
        commands = [DeviceCommand.from_dict(d) for d in docs
                    if d.get("device_id") == device_id]
        return commands[:limit]

    # ---------- 连接 ----------

    def connect(self, device_id: str) -> Device:
        device = self.get_device(device_id)
        self._connector.connect(device)
        self._save_device(device)
        self._kernel.audit.record(
            "device.connected", actor="user:api",
            entity_type="device", entity_id=device.device_id,
            payload={"transport": str(device.transport)},
        )
        return device

    def disconnect(self, device_id: str) -> Device:
        device = self.get_device(device_id)
        self._connector.disconnect(device)
        self._save_device(device)
        self._kernel.audit.record(
            "device.disconnected", actor="user:api",
            entity_type="device", entity_id=device.device_id,
            payload={"transport": str(device.transport)},
        )
        return device

    # ---------- 读数 ----------

    def read(self, device_id: str, metric: str) -> DeviceReading:
        device = self.get_device(device_id)
        try:
            reading = self._connector.read(device, metric)
        except DeviceUnavailableError:
            # 失败读数也留痕（不可静默）：落库 + 审计，再抛给上层转 503
            self._kernel.audit.record(
                "device.read_failed", actor="user:api",
                entity_type="device", entity_id=device.device_id,
                payload={"metric": metric, "fault": device.fault},
            )
            raise
        self._docs.save("device_reading", reading.reading_id, None, reading.to_dict())
        if reading.quality != "ok":
            self._kernel.audit.record(
                "device.read_degraded", actor="user:api",
                entity_type="device", entity_id=device.device_id,
                payload={"metric": metric, "quality": reading.quality,
                         "value": reading.value},
            )
        return reading

    # ---------- 指令 ----------

    def command(self, device_id: str, action: str, params: dict | None = None,
                *, scopes: list[str] | None = None, approved: bool = False,
                idempotency_key: str | None = None) -> DeviceCommand:
        device = self.get_device(device_id)
        if device.status != DeviceStatus.ONLINE:
            raise DeviceUnavailableError(
                f"设备未连接: {device_id}（指令下发前先 connect）",
                details={"device_id": device_id, "status": str(device.status)},
            )
        if action not in device.capabilities:
            raise NotFoundError(
                f"设备 {device_id} 不支持指令 {action!r}，已声明: {device.capabilities}"
            )
        command = DeviceCommand(
            command_id=f"cmd-{stable_hash(device_id + action + str(params or {}))[:12]}",
            device_id=device_id,
            action=action,
            params=params or {},
        )
        receipt = self._invoker.invoke(
            f"hw-{device_id}",
            {"action": action, "params": params or {}},
            scopes=scopes or [],
            approved=approved,
            idempotency_key=idempotency_key,
        )
        command.receipt = receipt
        command.status = "acked" if receipt.get("status") == "succeeded" else "failed"
        command.result = receipt.get("output", {})
        if command.status == "failed":
            command.error = receipt.get("error")
        self._docs.save("device_command", command.command_id, None, command.to_dict())
        self._kernel.audit.record(
            "device.command", actor="user:api",
            entity_type="device", entity_id=device.device_id,
            payload={"action": action, "status": command.status,
                     "attempts": receipt.get("attempts"),
                     "idempotent_replay": receipt.get("idempotent_replay", False)},
        )
        return command


def default_mock_devices() -> list[Device]:
    """默认模拟设备（离线演示三件套）；比赛映射由 CMP-004 经 register_device 增删。"""
    return [
        Device(
            device_id="env-sensor-01",
            name="环境传感器",
            kind="sensor",
            transport="mock",
            capabilities=["temperature", "humidity"],
            connection={"port": "/dev/ttyUSB0", "baud": 9600, "timeout_seconds": 5},
            permission_scopes=["hardware:read"],
            risk_level="low",
            description="温湿度采集（演示基线值，synthetic 质量）",
        ),
        Device(
            device_id="gate-controller-01",
            name="闸机控制器",
            kind="gate",
            transport="mock",
            capabilities=["open_gate", "close_gate", "reset"],
            connection={"port": "/dev/ttyUSB1", "baud": 115200, "timeout_seconds": 5},
            permission_scopes=["hardware:write"],
            risk_level="medium",
            description="闸机开关（中风险：指令需人工确认）",
        ),
        Device(
            device_id="display-01",
            name="推荐显示屏",
            kind="display",
            transport="mock",
            capabilities=["set_display", "set_recommendation", "reset"],
            connection={"address": "mock://display-01", "timeout_seconds": 5},
            permission_scopes=["hardware:write"],
            risk_level="low",
            description="决策推荐输出屏（低风险：无需确认）",
        ),
    ]
