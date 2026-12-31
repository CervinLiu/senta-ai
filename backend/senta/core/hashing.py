"""稳定哈希：用于内容寻址、缓存命中、去重与证据一致性。"""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def stable_hash(value: Any) -> str:
    """对任意可 JSON 化结构计算稳定哈希（键排序，与插入顺序无关）。"""
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def content_hash(text: str | bytes) -> str:
    if isinstance(text, str):
        text = text.encode("utf-8")
    return hashlib.sha256(text).hexdigest()
