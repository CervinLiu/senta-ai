"""消息翻译（SDA-I18N-001，1.0.16）：key → locale 文案 + 参数替换。

不变量：
- 稳定 error_code + locale message：code 永不翻译，message 按 locale 渲染；
- 缺失 key 回落 key 本身（调用方立刻可见，不静默显示空白）；
- 占位参数 {name} 缺失时原样保留并在 strict 模式报错（测试用）；
- 目录完整性在 import 时校验（缺语言启动即败）。
"""

from __future__ import annotations

from typing import Any

from senta.i18n.catalog import CATALOG, validate_catalog
from senta.i18n.locales import (
    DEFAULT_LOCALE,
    EN,
    JA_JP,
    SUPPORTED_LOCALES,
    ZH_CN,
    ZH_TW,
    normalize_locale,
)

validate_catalog(CATALOG)


def t(key: str, locale: str = DEFAULT_LOCALE, strict: bool = False, **params: Any) -> str:
    """翻译单条消息；locale 不受支持时归一/回落默认。"""
    normalized = normalize_locale(locale) or DEFAULT_LOCALE
    messages = CATALOG.get(key)
    if messages is None:
        if strict:
            raise KeyError(f"消息目录缺少 key: {key}")
        return key
    text = messages.get(normalized) or messages.get(DEFAULT_LOCALE) or key
    if params:
        try:
            text = text.format(**params)
        except (KeyError, IndexError, ValueError):
            if strict:
                raise
            return text
    return text


def translate_mapping(value: Any, locale: str = DEFAULT_LOCALE) -> Any:
    """递归翻译容器内的可翻译字段。

    约定（稳定契约）：
    - dict 中 "_i18n_key" 字段给出消息 key，其余字段作为参数；
    渲染结果写入 "message"（不破坏既有字段，调用方二选一）；
    - 字符串值若形如 "i18n:<key>" 且目录命中，就地替换为译文。
    """
    normalized = normalize_locale(locale) or DEFAULT_LOCALE
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            out[key] = translate_mapping(item, normalized)
        i18n_key = value.get("_i18n_key")
        if isinstance(i18n_key, str) and i18n_key in CATALOG:
            params = {k: v for k, v in value.items() if not k.startswith("_")}
            out["message"] = t(i18n_key, normalized, **params)
        return out
    if isinstance(value, list):
        return [translate_mapping(item, normalized) for item in value]
    if isinstance(value, tuple):
        return tuple(translate_mapping(item, normalized) for item in value)
    if isinstance(value, str) and value.startswith("i18n:"):
        key = value[len("i18n:"):]
        if key in CATALOG:
            return t(key, normalized)
    return value


def supported_locales() -> tuple[str, ...]:
    return SUPPORTED_LOCALES
