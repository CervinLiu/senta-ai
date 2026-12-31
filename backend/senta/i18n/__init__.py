"""SDA 国际化（SDA-I18N-001，1.0.16）：四语言消息目录与解析。

公开面：
- t / translate_mapping：翻译入口；
- resolve_locale / locale_from_headers：语言解析（X-Locale 显式 > Accept-Language > 默认）；
- SUPPORTED_LOCALES / DEFAULT_LOCALE：受支持语言（zh-CN/zh-TW/en/ja-JP）。
"""

from senta.i18n.catalog import CATALOG, validate_catalog
from senta.i18n.locales import (
    DEFAULT_LOCALE,
    EN,
    JA_JP,
    LOCALE_HEADER,
    SUPPORTED_LOCALES,
    ZH_CN,
    ZH_TW,
    locale_from_headers,
    normalize_locale,
    parse_accept_language,
    resolve_locale,
)
from senta.i18n.translator import supported_locales, t, translate_mapping

__all__ = [
    "CATALOG", "DEFAULT_LOCALE", "EN", "JA_JP", "LOCALE_HEADER", "SUPPORTED_LOCALES",
    "ZH_CN", "ZH_TW", "locale_from_headers", "normalize_locale",
    "parse_accept_language", "resolve_locale", "supported_locales", "t",
    "translate_mapping", "validate_catalog",
]
