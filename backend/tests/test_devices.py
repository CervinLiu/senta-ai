"""硬件 Connector 与 Device API 测试（SDA-CON-003）。

治理语义验证：
- 指令与普通连接器同链：权限范围 → 确认门 → 超时/重试/幂等 → 回执 → 补偿；
- mock 读数恒 synthetic（演示数据不冒充真实传感器）；故障注入走 503 语义；
- 比赛 Profile 下内置模拟设备豁免外部执行阻断；
- 比赛串口/传感器映射归 CMP-004：核心只验通用设备面。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.connectors import (
    HardwareBridge,
    MockHardwareConnector,
    ToolInvoker,
    build_default_registry,
    default_mock_devices,
)
from senta.core.config import load_config
from senta.core.errors import DeviceUnavailableError, NotFoundError, PermissionDeniedError
from senta.domain.device import COMMAND_STATUSES, Device, DeviceStatus
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


def make_kernel() -> SdaKernel:
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"},
                "decision": {"hard_constraint_action": "eliminate"},
                "api": {}, "logging": {}, "governance": {}},
        storage=MemoryStorageAdapter(),
    )


@pytest.fixture
def kernel() -> SdaKernel:
    return make_kernel()


@pytest.fixture
def bridge(kernel) -> HardwareBridge:
    registry, _, _ = build_default_registry()
    invoker = ToolInvoker(registry)
    connector = MockHardwareConnector()
    for device in default_mock_devices():
        connector.add_device(device)
    return HardwareBridge(kernel, registry, invoker, connector)


# ================= 模拟传输 =================


def test_mock_reads_are_deterministic(bridge):
    bridge.connect("env-sensor-01")
    first = bridge.read("env-sensor-01", "temperature")
    second = bridge.read("env-sensor-01", "temperature")
    assert first.value == 23.8  # 基线 23.5 + 0.3×1
    assert second.value == 24.1  # 步进确定性
    assert first.quality == "synthetic"  # 演示数据绝不冒充真实采集
    assert first.unit == "°C"


def test_read_requires_connection(bridge):
    with pytest.raises(DeviceUnavailableError, match="未连接"):
        bridge.read("env-sensor-01", "temperature")


def test_read_unknown_metric(bridge):
    bridge.connect("env-sensor-01")
    with pytest.raises(NotFoundError, match="不支持指标"):
        bridge.read("env-sensor-01", "pressure")


def test_fault_injection_offline(bridge):
    device = bridge.get_device("env-sensor-01")
    device.fault = "offline"
    with pytest.raises(DeviceUnavailableError, match="离线"):
        bridge.connect("env-sensor-01")


def test_fault_injection_degraded_quality(bridge):
    bridge.connect("env-sensor-01")
    device = bridge.get_device("env-sensor-01")
    device.fault = "degraded"
    reading = bridge.read("env-sensor-01", "temperature")
    assert reading.quality == "degraded"


def test_command_state_machine(bridge):
    bridge.connect("gate-controller-01")
    opened = bridge.command("gate-controller-01", "open_gate", approved=True)
    assert opened.status == "acked"
    assert opened.result["state"]["gate"] == "open"
    closed = bridge.command("gate-controller-01", "close_gate", approved=True)
    assert closed.result["state"]["gate"] == "closed"
    reset = bridge.command("gate-controller-01", "reset", approved=True)
    assert reset.result["state"] == {}  # reset 清空全部状态


def test_command_unknown_action(bridge):
    bridge.connect("gate-controller-01")
    with pytest.raises(NotFoundError, match="不支持指令"):
        bridge.command("gate-controller-01", "fly", approved=True)


def test_command_statuses_constant():
    assert COMMAND_STATUSES == ("pending", "acked", "failed")


# ================= 设备桥治理链 =================


def test_register_device_exposes_connector(bridge, kernel):
    device = bridge.register_device(Device(
        device_id="distance-sensor-01", name="距离传感器",
        kind="sensor", capabilities=["distance_cm"],
        permission_scopes=["hardware:read"], risk_level="low",
    ))
    assert device.device_id == "distance-sensor-01"
    manifest = bridge._registry.get("hw-distance-sensor-01")
    assert manifest.capabilities == ["distance_cm"]
    assert manifest.provider == "internal"  # 内置模拟：competition 下豁免外部阻断
    # 落库可查
    assert bridge.get_device("distance-sensor-01").name == "距离传感器"


def test_get_missing_device(bridge):
    with pytest.raises(NotFoundError, match="设备不存在"):
        bridge.get_device("nope")


def test_connect_disconnect_audited(bridge, kernel):
    bridge.connect("display-01")
    assert bridge.get_device("display-01").status == DeviceStatus.ONLINE
    bridge.disconnect("display-01")
    assert bridge.get_device("display-01").status == DeviceStatus.OFFLINE
    events = [e["event_type"] for e in kernel.audit.list()]
    assert "device.connected" in events
    assert "device.disconnected" in events


def test_readings_history_and_failed_read_audit(bridge, kernel):
    bridge.connect("env-sensor-01")
    bridge.read("env-sensor-01", "temperature")
    bridge.read("env-sensor-01", "temperature")
    assert len(bridge.readings("env-sensor-01")) == 2
    # 故障读数：留痕 + 抛错（不静默）
    device = bridge.get_device("env-sensor-01")
    device.fault = "error"
    with pytest.raises(DeviceUnavailableError):
        bridge.read("env-sensor-01", "temperature")
    events = [e["event_type"] for e in kernel.audit.list()]
    assert "device.read_failed" in events


def test_command_requires_connection(bridge):
    with pytest.raises(DeviceUnavailableError, match="未连接"):
        bridge.command("gate-controller-01", "open_gate", approved=True)


def test_command_confirm_gate(bridge):
    bridge.connect("gate-controller-01")
    with pytest.raises(PermissionDeniedError, match="人工确认"):
        bridge.command("gate-controller-01", "open_gate")
    # 低风险设备免确认
    bridge.connect("display-01")
    cmd = bridge.command("display-01", "set_display", {"text": "方案A"})
    assert cmd.status == "acked"


def test_command_permission_scope(bridge):
    bridge.connect("display-01")
    cmd = bridge.command("display-01", "set_display", {"text": "x"},
                         scopes=["hardware:write"])
    assert cmd.status == "acked"
    with pytest.raises(PermissionDeniedError, match="权限范围"):
        bridge.command("display-01", "set_display", {"text": "x"},
                       scopes=["hardware:admin"])


def test_command_idempotent_replay(bridge):
    bridge.connect("display-01")
    first = bridge.command("display-01", "set_display", {"text": "first"},
                           idempotency_key="k1")
    replay = bridge.command("display-01", "set_display", {"text": "second"},
                            idempotency_key="k1")
    assert replay.receipt.get("idempotent_replay") is True
    assert replay.receipt["output"] == first.receipt["output"]  # 重放不二次执行


def test_command_audited(bridge, kernel):
    bridge.connect("display-01")
    bridge.command("display-01", "set_display", {"text": "x"})
    events = [e for e in kernel.audit.list() if e["event_type"] == "device.command"]
    assert len(events) == 1
    assert events[0]["payload"]["action"] == "set_display"
    assert len(bridge.commands("display-01")) == 1


def test_command_compensation(bridge):
    bridge.connect("display-01")
    bridge.command("display-01", "set_display", {"text": "hello"})
    result = bridge._invoker.compensate(
        "hw-display-01", {"output": {"state": {"display": "hello"}}}
    )
    assert result["status"] == "compensated"
    assert result["output"]["state"] == {}  # reset 清空


# ================= Device API =================


@pytest.fixture
def client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


@pytest.fixture
def auth(client):
    return {"X-API-Key": "test-key"}


def test_devices_api_requires_auth(client):
    assert client.get("/v1/devices").status_code == 401


def test_devices_api_full_flow(client, auth):
    # 列表含三台默认模拟设备
    resp = client.get("/v1/devices", headers=auth)
    assert resp.status_code == 200
    ids = {d["device_id"] for d in resp.json()["data"]}
    assert {"env-sensor-01", "gate-controller-01", "display-01"} <= ids

    # 连接 + 读数
    assert client.post("/v1/devices/env-sensor-01/connect", headers=auth).status_code == 200
    resp = client.post("/v1/devices/env-sensor-01/read",
                       json={"metric": "temperature"}, headers=auth)
    assert resp.status_code == 200
    assert resp.json()["data"]["quality"] == "synthetic"

    # 读数历史
    resp = client.get("/v1/devices/env-sensor-01/readings", headers=auth)
    assert len(resp.json()["data"]) == 1

    # 指令（低风险免确认）
    client.post("/v1/devices/display-01/connect", headers=auth)
    resp = client.post("/v1/devices/display-01/command",
                       json={"action": "set_display", "params": {"text": "方案A"}},
                       headers=auth)
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "acked"

    # 指令历史
    resp = client.get("/v1/devices/display-01/commands", headers=auth)
    assert len(resp.json()["data"]) == 1

    # 断开
    resp = client.post("/v1/devices/env-sensor-01/disconnect", headers=auth)
    assert resp.json()["data"]["status"] == "offline"


def test_devices_api_error_paths(client, auth):
    # 设备不存在
    assert client.get("/v1/devices/nope", headers=auth).status_code == 404
    # metric 为空
    assert client.post("/v1/devices/env-sensor-01/read", json={}, headers=auth).status_code == 400
    # 未连接读数 → 503
    resp = client.post("/v1/devices/env-sensor-01/read",
                       json={"metric": "temperature"}, headers=auth)
    assert resp.status_code == 503
    assert resp.json()["error"]["code"] == "device_unavailable"
    # 未连接指令 → 503
    resp = client.post("/v1/devices/display-01/command",
                       json={"action": "set_display"}, headers=auth)
    assert resp.status_code == 503
    # 中风险未批准 → 403
    client.post("/v1/devices/gate-controller-01/connect", headers=auth)
    resp = client.post("/v1/devices/gate-controller-01/command",
                       json={"action": "open_gate"}, headers=auth)
    assert resp.status_code == 403
    # 批准后成功
    resp = client.post("/v1/devices/gate-controller-01/command",
                       json={"action": "open_gate", "approved": True}, headers=auth)
    assert resp.status_code == 200


def test_devices_visible_as_connectors(client, auth):
    resp = client.get("/v1/connectors", headers=auth)
    ids = {c["connector_id"] for c in resp.json()["data"]["connectors"]}
    assert "hw-env-sensor-01" in ids
    assert "hw-gate-controller-01" in ids
    # 不泄露连接拓扑以外的敏感信息（连接器清单本就只暴露能力）
    for c in resp.json()["data"]["connectors"]:
        if c["connector_id"].startswith("hw-"):
            assert c["has_credentials"] is False


def test_competition_profile_mock_devices_still_work():
    """比赛 Profile 阻断真实外部执行，但内置模拟设备（provider=internal）仍可演示。"""
    config = load_config("competition", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    client = TestClient(create_app(config))
    auth = {"X-API-Key": "test-key"}
    client.post("/v1/devices/display-01/connect", headers=auth)
    resp = client.post("/v1/devices/display-01/command",
                       json={"action": "set_display", "params": {"text": "推荐方案A"}},
                       headers=auth)
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "acked"
