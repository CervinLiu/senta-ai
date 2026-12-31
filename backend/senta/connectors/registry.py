"""连接器注册与凭据抽象（SDA-CON-001）。

- ConnectorRegistry：注册/查询 ConnectorManifest；列出能力不泄露密钥；
- CredentialProvider：凭据只从环境/密钥管理注入，绝不进代码与文档；
- PermissionScope：权限范围最小化校验。
"""

from __future__ import annotations

import os
from typing import Any

from senta.core.errors import NotFoundError, PermissionDeniedError, ValidationError
from senta.domain.connector import ConnectorManifest


class CredentialProvider:
    """凭据抽象：环境变量优先；支持 per-connector 命名空间 SDA_CONN_<ID>_<KEY>。"""

    def __init__(self, env: dict | None = None) -> None:
        self._env = env if env is not None else dict(os.environ)

    def get(self, connector_id: str, key: str) -> str:
        namespaced = f"SDA_CONN_{connector_id.upper().replace('-', '_')}_{key.upper()}"
        value = self._env.get(namespaced) or self._env.get(key.upper())
        if not value:
            raise NotFoundError(f"连接器 {connector_id} 缺少凭据 {key}（环境变量 {namespaced}）")
        return value

    def has(self, connector_id: str, key: str) -> bool:
        try:
            self.get(connector_id, key)
            return True
        except NotFoundError:
            return False


class PermissionScope:
    def __init__(self, allowed: set[str] | None = None) -> None:
        self.allowed = allowed or set()

    def check(self, connector: ConnectorManifest, requested_scopes: list[str]) -> None:
        missing = [s for s in requested_scopes if s not in set(connector.permission_scopes)]
        if missing:
            raise PermissionDeniedError(
                f"连接器 {connector.connector_id} 未声明权限范围: {missing}",
                details={"declared": connector.permission_scopes, "requested": requested_scopes},
            )
        not_granted = [s for s in requested_scopes if self.allowed and s not in self.allowed]
        if not_granted:
            raise PermissionDeniedError(
                f"当前上下文未授权范围: {not_granted}",
                details={"granted": sorted(self.allowed)},
            )


class ConnectorRegistry:
    def __init__(self, credentials: CredentialProvider | None = None) -> None:
        self._manifests: dict[str, ConnectorManifest] = {}
        self._handlers: dict[str, Any] = {}
        self.credentials = credentials or CredentialProvider()

    def register(self, manifest: ConnectorManifest, handler: Any | None = None) -> None:
        self._manifests[manifest.connector_id] = manifest
        if handler is not None:
            self._handlers[manifest.connector_id] = handler

    def get(self, connector_id: str) -> ConnectorManifest:
        manifest = self._manifests.get(connector_id)
        if manifest is None:
            raise NotFoundError(f"连接器未注册: {connector_id}")
        return manifest

    def list_capabilities(self, include_secrets: bool = False) -> list[dict]:
        """列出能力清单。默认不泄露任何凭据信息。"""
        result = []
        for manifest in self._manifests.values():
            result.append(
                {
                    "connector_id": manifest.connector_id,
                    "name": manifest.name,
                    "capabilities": manifest.capabilities,
                    "risk_level": str(manifest.risk_level),
                    "enabled": manifest.enabled,
                    "provider": manifest.provider,
                    "has_credentials": (
                        False if not include_secrets
                        else self._credential_summary(manifest)
                    ),
                }
            )
        return result

    def _credential_summary(self, manifest: ConnectorManifest) -> dict:
        # 仅返回"是否已配置"，绝不返回值本身
        return {"configured": bool(self._env_keys(manifest))}

    def _env_keys(self, manifest: ConnectorManifest) -> list[str]:
        prefix = f"SDA_CONN_{manifest.connector_id.upper().replace('-', '_')}_"
        return [k for k in self.credentials._env if k.startswith(prefix)]

    def handler(self, connector_id: str) -> Any:
        if connector_id not in self._handlers:
            raise NotFoundError(f"连接器无处理器: {connector_id}")
        return self._handlers[connector_id]

    def validate_manifest(self, manifest: ConnectorManifest) -> None:
        required = ["connector_id", "name", "capabilities", "permission_scopes", "timeout_seconds"]
        data = manifest.model_dump()
        missing = [f for f in required if not data.get(f)]
        if missing:
            raise ValidationError(f"ConnectorManifest 缺少必填字段: {missing}")
