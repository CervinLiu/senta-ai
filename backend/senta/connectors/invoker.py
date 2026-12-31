"""ToolInvoker：超时、重试、幂等、回执与撤销/补偿（SDA-CON-002）。

competition Profile 下外部执行一律阻断（由治理层强制）；
失败必须留痕并给出补偿路径，不允许静默成功。
"""

from __future__ import annotations

import time

from senta.core.errors import HighRiskBlockedError, PermissionDeniedError
from senta.connectors.registry import ConnectorRegistry, PermissionScope
from senta.domain.connector import ConnectorManifest


def _is_internal_mock(manifest: ConnectorManifest) -> bool:
    """内置模拟连接器（internal provider / internal_mock 数据去向）不视为外部执行。

    competition Profile 阻断的是真实外部副作用（付款/发送/发布等）；
    内置 mock 连接器只在本进程内改状态，仍可演示，且照常走确认门。
    """
    return manifest.provider == "internal" or manifest.data_destination == "internal_mock"


class ToolInvoker:
    def __init__(
        self,
        registry: ConnectorRegistry,
        scope: PermissionScope | None = None,
        external_execution_allowed: bool = True,
        confirm_required_levels: tuple[str, ...] = ("medium", "high"),
    ) -> None:
        self.registry = registry
        self.scope = scope or PermissionScope()
        self.external_execution_allowed = external_execution_allowed
        self.confirm_required_levels = confirm_required_levels
        self._idempotency_store: dict[str, dict] = {}

    def invoke(
        self,
        connector_id: str,
        payload: dict,
        *,
        scopes: list[str] | None = None,
        approved: bool = False,
        idempotency_key: str | None = None,
        timeout_seconds: int | None = None,
    ) -> dict:
        manifest = self.registry.get(connector_id)
        if not manifest.enabled:
            raise PermissionDeniedError(f"连接器已禁用: {connector_id}")

        # 1. 权限范围
        self.scope.check(manifest, scopes or [])

        # 2. 外部执行开关（competition Profile）：内置模拟连接器豁免
        if not self.external_execution_allowed and not _is_internal_mock(manifest):
            raise HighRiskBlockedError(
                f"外部执行被 Profile 关闭（connector={connector_id}）",
                details={"connector_id": connector_id},
            )

        # 3. 风险确认门
        level = str(manifest.risk_level)
        if level in self.confirm_required_levels and not approved:
            raise PermissionDeniedError(
                f"连接器调用需要人工确认（connector={connector_id}, level={level}）",
                details={"connector_id": connector_id, "level": level},
            )

        # 4. 幂等
        if manifest.idempotent and idempotency_key:
            cached = self._idempotency_store.get(f"{connector_id}:{idempotency_key}")
            if cached is not None:
                return {**cached, "idempotent_replay": True}

        handler = self.registry.handler(connector_id)
        timeout = timeout_seconds or manifest.timeout_seconds
        attempts = 0
        last_error: Exception | None = None
        while attempts <= manifest.retry:
            attempts += 1
            started = time.monotonic()
            try:
                result = handler(payload, timeout=timeout)
                receipt = {
                    "connector_id": connector_id,
                    "status": "succeeded",
                    "output": result,
                    "attempts": attempts,
                    "latency_ms": int((time.monotonic() - started) * 1000),
                    "compensation": manifest.compensation,
                }
                if manifest.idempotent and idempotency_key:
                    self._idempotency_store[f"{connector_id}:{idempotency_key}"] = receipt
                return receipt
            except Exception as exc:
                last_error = exc
        receipt = {
            "connector_id": connector_id,
            "status": "failed",
            "error": str(last_error),
            "attempts": attempts,
            "compensation": manifest.compensation,
        }
        return receipt

    def invoke_by_capability(
        self,
        capability: str,
        payload: dict,
        *,
        scopes: list[str] | None = None,
        approved: bool = False,
        idempotency_key: str | None = None,
        timeout_seconds: int | None = None,
    ) -> dict:
        """F29.2：按能力挑连接器，而不是把平台名写死在调用处。

        选择逻辑交给 ``select_connector``；没有可用连接器时如实返回
        ``no_match``，不静默换用别的渠道。
        """
        from senta.framework.extensions import select_connector

        picked = select_connector(self.registry.list_capabilities(), capability)
        target = picked.get("selected")
        if not target:
            return {
                "status": "no_match",
                "capability": capability,
                "reason": picked.get("reason") or "没有已注册连接器声明该能力",
                "candidates": picked.get("candidates", []),
            }
        receipt = self.invoke(
            target, payload, scopes=scopes, approved=approved,
            idempotency_key=idempotency_key, timeout_seconds=timeout_seconds,
        )
        return {**receipt, "selected_by": "capability", "capability": capability,
                "selection": picked}

    def compensate(self, connector_id: str, receipt: dict) -> dict:
        """撤销/补偿接口：按 manifest.compensation 调用处理器的 compensate 动作。"""
        manifest = self.registry.get(connector_id)
        handler = self.registry.handler(connector_id)
        if hasattr(handler, "compensate"):
            result = handler.compensate(receipt)
            return {"connector_id": connector_id, "status": "compensated", "output": result}
        return {
            "connector_id": connector_id,
            "status": "compensation_required",
            "note": manifest.compensation or "需人工执行补偿",
        }
