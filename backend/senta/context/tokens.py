"""Token 预算与估算（SDA-CTX-003）。中英混合文本保守估算：CJK 每字约 1 token，其他每 4 字符 1 token。"""

from __future__ import annotations

import re

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    cjk = len(_CJK_RE.findall(text))
    other = len(text) - cjk
    return cjk + (other // 4 if other else 0)


def fits_budget(texts: list[str], budget: int) -> tuple[list[str], int]:
    """按优先级顺序装入文本，返回 (装入列表, 剩余预算)。"""
    selected: list[str] = []
    remaining = budget
    for text in texts:
        cost = estimate_tokens(text)
        if cost <= remaining:
            selected.append(text)
            remaining -= cost
    return selected, remaining
