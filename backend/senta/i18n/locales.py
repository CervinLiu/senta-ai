"""语言标签解析（SDA-I18N-001，1.0.16）：四语言支持与显式覆盖。

优先级（从高到低）：
1. 显式覆盖头 X-Locale（API 调用方强制指定，q 值不参与）；
2. Accept-Language 标准头（按 q 值权重排序匹配）；
3. 部署默认语言（config.i18n.default_locale，默认 zh-CN）。

匹配规则：
- zh / zh-CN / zh-Hans → zh-CN；zh-TW / zh-Hant / zh-HK / zh-MO → zh-TW；
- en / en-US / en-GB 及任意 en-* → en；ja 及任意 ja-* → ja-JP；
- 完全不支持的语言回落默认，不报错（语言是体验层，不是权限层）。
"""

from __future__ import annotations

# 受支持语言（稳定代码，新增语言只能追加，不得改既有代码）
ZH_CN = "zh-CN"
ZH_TW = "zh-TW"
EN = "en"
JA_JP = "ja-JP"

SUPPORTED_LOCALES: tuple[str, ...] = (ZH_CN, ZH_TW, EN, JA_JP)
DEFAULT_LOCALE = ZH_CN

_LOCALE_HEADER = "X-Locale"

# 语言子标签 → 受支持代码的归一映射（大小写不敏感）
_ALIASES: dict[str, str] = {
    "zh": ZH_CN, "zh-cn": ZH_CN, "zh-hans": ZH_CN, "zh-hans-cn": ZH_CN,
    "zh-tw": ZH_TW, "zh-hant": ZH_TW, "zh-hant-tw": ZH_TW,
    "zh-hk": ZH_TW, "zh-mo": ZH_TW,
    "en": EN, "en-us": EN, "en-gb": EN,
    "ja": JA_JP, "ja-jp": JA_JP,
}


def normalize_locale(tag: str) -> str | None:
    """归一化语言标签；不支持返回 None（调用方回落默认）。"""
    if not tag:
        return None
    key = tag.strip().lower()
    if key in _ALIASES:
        return _ALIASES[key]
    primary = key.split("-")[0]
    return _ALIASES.get(primary)


def parse_accept_language(header: str) -> str | None:
    """解析 Accept-Language：按 q 值降序取第一个受支持语言。"""
    if not header:
        return None
    candidates: list[tuple[float, str]] = []
    for part in header.split(","):
        item = part.strip()
        if not item:
            continue
        if ";" in item:
            tag, _, params = item.partition(";")
            q = 1.0
            for param in params.split(";"):
                key, _, value = param.strip().partition("=")
                if key == "q":
                    try:
                        q = float(value)
                    except ValueError:
                        q = 0.0
        else:
            tag, q = item, 1.0
        candidates.append((q, tag.strip()))
    candidates.sort(key=lambda c: c[0], reverse=True)
    for _q, tag in candidates:
        normalized = normalize_locale(tag)
        if normalized is not None:
            return normalized
    return None


def resolve_locale(
    explicit: str = "",
    accept_language: str = "",
    default: str = DEFAULT_LOCALE,
) -> str:
    """三级优先级解析最终语言（显式 > Accept-Language > 默认）。

    显式指定但不支持 → 直接回落默认（显式即意图，不串用协商头猜别的语言）。
    """
    fallback = normalize_locale(default) or DEFAULT_LOCALE
    if explicit:
        return normalize_locale(explicit) or fallback
    if accept_language:
        return parse_accept_language(accept_language) or fallback
    return fallback


def locale_from_headers(headers, default: str = DEFAULT_LOCALE) -> str:
    """从请求头解析语言（X-Locale 显式覆盖 > Accept-Language > 默认）。"""
    getter = getattr(headers, "get", None)
    if getter is None:
        return normalize_locale(default) or DEFAULT_LOCALE
    explicit = getter(_LOCALE_HEADER, "") or ""
    accept = getter("Accept-Language", "") or ""
    return resolve_locale(explicit=explicit, accept_language=accept, default=default)


LOCALE_HEADER = _LOCALE_HEADER
