"""版本兼容策略：schema_version 主版本不同即不兼容；次版本向后兼容。"""

from __future__ import annotations

from senta.core.errors import ValidationError

SCHEMA_VERSION = "1.0"


def check_compatible(incoming: str | None, supported: str = SCHEMA_VERSION) -> bool:
    if not incoming:
        return True
    return incoming.split(".")[0] == supported.split(".")[0]


def require_compatible(incoming: str | None, supported: str = SCHEMA_VERSION) -> None:
    if not check_compatible(incoming, supported):
        raise ValidationError(
            f"schema_version 不兼容: 收到 {incoming}，支持 {supported}",
            details={"incoming": incoming, "supported": supported},
        )
