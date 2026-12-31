"""连接器清单：ConnectorManifest 必须声明的全部字段（SDA-CON-001）。"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.domain.base import SdaEntity


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class ConnectorManifest(SdaEntity):
    connector_id: str
    name: str
    version: str = "1.0.0"
    capabilities: list[str] = Field(default_factory=list)
    input_schema: dict = Field(default_factory=dict)
    output_schema: dict = Field(default_factory=dict)
    # 权限范围（最小化）；数据去向；超时/重试/幂等/撤销补偿
    permission_scopes: list[str] = Field(default_factory=list)
    data_destination: str = ""
    timeout_seconds: int = 30
    retry: int = 1
    idempotent: bool = False
    compensation: dict | None = None
    cost_per_call: float = 0.0
    risk_level: RiskLevel = RiskLevel.LOW
    provider: str = "internal"  # 供应商信息只存在于 manifest，不进业务逻辑
    enabled: bool = True
