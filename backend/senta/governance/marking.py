"""五类标记（SDA-GOV-001）：事实/偏好/假设/推断/未知。

事实必须可追溯；无依据时必须标记未知，禁止静默编造。
"""

from __future__ import annotations

from typing import Any

from senta.domain.context import StatementKind

VALID_KINDS = {k.value for k in StatementKind}


def validate_marking(kind: str, source_ids: list[str] | None = None) -> None:
    from senta.core.errors import ValidationError

    if kind not in VALID_KINDS:
        raise ValidationError(f"未知标记类型: {kind}，可选: {sorted(VALID_KINDS)}")
    if kind == "fact" and not source_ids:
        raise ValidationError("事实标记必须带 source_ids（来源绑定）")


def mark(payload: dict[str, Any], kind: str, source_ids: list[str] | None = None) -> dict[str, Any]:
    validate_marking(kind, source_ids)
    return {**payload, "kind": kind, "source_ids": source_ids or []}


def missing_sources(items: list[dict]) -> list[dict]:
    """找出缺少来源的事实类条目（幻觉抑制）。"""
    return [i for i in items if i.get("kind") == "fact" and not i.get("source_ids")]
