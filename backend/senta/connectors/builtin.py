"""内置模拟连接器：通知器与硬件桥（比赛/离线演示用）。

不接入真实第三方平台（当前边界）；真实连接器经同一 Manifest 协议注册。
"""

from __future__ import annotations

from senta.connectors.registry import ConnectorRegistry
from senta.domain.connector import ConnectorManifest, RiskLevel


class MockNotifierConnector:
    """模拟通知：记录到内部列表，不真正发送。"""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    def __call__(self, payload: dict, timeout: int = 30) -> dict:
        record = {
            "channel": payload.get("channel", "console"),
            "message": payload.get("message", ""),
        }
        self.sent.append(record)
        return {"delivered": False, "mock": True, "record": record}

    @staticmethod
    def manifest() -> ConnectorManifest:
        return ConnectorManifest(
            connector_id="mock-notifier",
            name="模拟通知器",
            capabilities=["notify"],
            permission_scopes=["notify:internal"],
            data_destination="internal_mock",
            timeout_seconds=10,
            retry=1,
            idempotent=True,
            compensation={"action": "none"},
            risk_level=RiskLevel.LOW,
            provider="internal",
        )


class MockHardwareBridgeConnector:
    """模拟硬件桥：把决策结果映射为状态输出（比赛演示用，不碰真实串口）。"""

    def __init__(self) -> None:
        self.state: dict = {"pointer": None, "gate": "closed", "display": ""}

    def __call__(self, payload: dict, timeout: int = 30) -> dict:
        action = payload.get("action")
        if action == "set_recommendation":
            self.state["pointer"] = payload.get("option_id")
            self.state["display"] = payload.get("option_name", "")
        elif action == "open_gate":
            self.state["gate"] = "open"
        elif action == "close_gate":
            self.state["gate"] = "closed"
        elif action == "reset":
            self.state = {"pointer": None, "gate": "closed", "display": ""}
        return {"mock": True, "state": dict(self.state)}

    def compensate(self, receipt: dict) -> dict:
        self.state = {"pointer": None, "gate": "closed", "display": ""}
        return {"reset": True, "state": dict(self.state)}

    @staticmethod
    def manifest() -> ConnectorManifest:
        return ConnectorManifest(
            connector_id="mock-hardware-bridge",
            name="模拟硬件桥",
            capabilities=["hardware_output"],
            permission_scopes=["hardware:write"],
            data_destination="internal_mock",
            timeout_seconds=5,
            retry=1,
            idempotent=True,
            compensation={"action": "reset_state"},
            risk_level=RiskLevel.MEDIUM,
            provider="internal",
        )


def build_default_registry(
) -> "tuple[ConnectorRegistry, MockNotifierConnector, MockHardwareBridgeConnector]":
    registry = ConnectorRegistry()
    notifier = MockNotifierConnector()
    hardware = MockHardwareBridgeConnector()
    registry.register(MockNotifierConnector.manifest(), notifier)
    registry.register(MockHardwareBridgeConnector.manifest(), hardware)
    return registry, notifier, hardware
