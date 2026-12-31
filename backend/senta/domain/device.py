"""硬件设备领域模型（SDA-CON-003）：设备、读数与指令。

边界：SDA 核心只定义通用设备抽象（注册/状态/读数/指令 + 治理链），
比赛具体串口/传感器映射归 CMP-004（比赛 Profile 层），不写死在核心。
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.domain.base import SdaEntity


class DeviceKind(str, Enum):
    SENSOR = "sensor"      # 只读采集（温湿度/距离/按键…）
    ACTUATOR = "actuator"  # 执行机构（电机/开关…）
    GATE = "gate"          # 门禁/闸机
    DISPLAY = "display"    # 显示输出
    BRIDGE = "bridge"      # 桥接器（状态输出，无物理设备）


class DeviceTransport(str, Enum):
    SERIAL = "serial"   # 串口（比赛硬件主通道，CMP-004 定映射）
    MOCK = "mock"       # 内置模拟（离线演示）
    HTTP = "http"       # HTTP 设备网关
    GPIO = "gpio"       # 树莓派类 GPIO


class DeviceStatus(str, Enum):
    ONLINE = "online"
    OFFLINE = "offline"
    BUSY = "busy"
    ERROR = "error"


# 指令状态机：pending → acked | failed（指令经治理链下发，回执必达）
COMMAND_STATUSES = ("pending", "acked", "failed")


class Device(SdaEntity):
    """一台注册的设备。连接参数（connection）只存非敏感拓扑信息，密钥走凭据层。"""

    device_id: str
    name: str
    kind: DeviceKind = DeviceKind.SENSOR
    transport: DeviceTransport = DeviceTransport.MOCK
    status: DeviceStatus = DeviceStatus.OFFLINE
    capabilities: list[str] = Field(default_factory=list)
    # 连接拓扑（port/baud/address…），绝不存密钥；真实传输的密钥经 CredentialProvider
    connection: dict = Field(default_factory=dict)
    # 治理声明：指令下发所需权限范围与风险等级（与 ConnectorManifest 同构）
    permission_scopes: list[str] = Field(default_factory=list)
    risk_level: str = "low"
    description: str = ""
    # 故障注入/演练标记（mock 传输）：读数质量恒带 synthetic，不冒充真实传感器
    fault: str | None = None


class DeviceReading(SdaEntity):
    """一条设备读数。quality 区分真实/降级/模拟——演示数据不得冒充真实采集。"""

    reading_id: str
    device_id: str
    metric: str
    value: float
    unit: str = ""
    quality: str = "ok"  # ok / degraded / synthetic
    timestamp: str = ""


class DeviceCommand(SdaEntity):
    """一条设备指令及其回执（状态机见 COMMAND_STATUSES）。"""

    command_id: str
    device_id: str
    action: str
    params: dict = Field(default_factory=dict)
    status: str = "pending"
    result: dict = Field(default_factory=dict)
    error: str | None = None
    receipt: dict = Field(default_factory=dict)
