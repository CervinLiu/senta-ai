"""连接器包：Manifest、Registry、CredentialProvider、ToolInvoker、内置模拟连接器、硬件设备桥。"""

from senta.connectors.builtin import (
    MockHardwareBridgeConnector,
    MockNotifierConnector,
    build_default_registry,
)
from senta.connectors.hardware import (
    HardwareBridge,
    HardwareConnector,
    MockHardwareConnector,
    default_mock_devices,
)
from senta.connectors.invoker import ToolInvoker
from senta.connectors.registry import ConnectorRegistry, CredentialProvider, PermissionScope

__all__ = [
    "ConnectorRegistry", "CredentialProvider", "PermissionScope", "ToolInvoker",
    "MockNotifierConnector", "MockHardwareBridgeConnector", "build_default_registry",
    "HardwareBridge", "HardwareConnector", "MockHardwareConnector",
    "default_mock_devices",
]
