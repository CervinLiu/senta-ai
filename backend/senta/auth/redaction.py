"""日志脱敏（SDA-SEC-001，1.0.16）：密钥/令牌/签名/私钥不得进日志、错误详情或导出物。

原则：脱敏在"出口"做（日志、错误信封 details、审计 payload），
存储侧本就只存哈希；正则覆盖常见形态，宁多勿漏——可疑片段一律掩码。
"""

from __future__ import annotations

import re
from typing import Any

_PATTERNS: list[tuple[re.Pattern, str]] = [
    # sk-live-/sk-dev- 前缀 API Key 与通用 Bearer
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{8,}"), "sk-***REDACTED***"),
    (re.compile(r"(?i)\bbearer\s+[A-Za-z0-9\-._~+/]{8,}=*"), "Bearer ***REDACTED***"),
    # PEM 私钥块（完整块优先；残缺头兜底——宁多勿漏，部分泄露同样掩到底）
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
                re.DOTALL), "***REDACTED_PRIVATE_KEY***"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*", re.DOTALL),
     "***REDACTED_PRIVATE_KEY_PARTIAL***"),
    # JWT 形（header.payload.signature）
    (re.compile(r"\beyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"), "***REDACTED_JWT***"),
    # 疑似长随机串（≥32 base64url 字符，且不是常见短词）——覆盖签名/哈希外泄场景
    (re.compile(r"\b[A-Za-z0-9_-]{43,}={0,2}\b"), "***REDACTED_SECRET***"),
]

# 公钥块按设计公开（设备登记/验签场景要原样出现），先占位保护再跑脱敏，最后还原
_PUBLIC_KEY_BLOCK = re.compile(
    r"-----BEGIN [A-Z ]*PUBLIC KEY-----.*?-----END [A-Z ]*PUBLIC KEY-----", re.DOTALL,
)
_PUBLIC_PLACEHOLDER = "\u0000SDA-PUBKEY-{}\u0000"

_MASK = "***REDACTED***"


def redact(text: Any) -> Any:
    """对字符串脱敏；非字符串原样返回（调用方对容器递归处理）。"""
    if not isinstance(text, str):
        return text
    protected: list[str] = []

    def _protect(match: re.Match) -> str:
        protected.append(match.group(0))
        return _PUBLIC_PLACEHOLDER.format(len(protected) - 1)

    out = _PUBLIC_KEY_BLOCK.sub(_protect, text)
    for pattern, replacement in _PATTERNS:
        out = pattern.sub(replacement, out)
    for index, block in enumerate(protected):
        out = out.replace(_PUBLIC_PLACEHOLDER.format(index), block)
    return out


_REDACT_KEYS = {
    "api_key", "apikey", "x-api-key", "authorization", "token", "access_token",
    "refresh_token", "secret", "password", "private_key", "signature", "key_hash",
    "token_secret", "pepper",
}


def redact_mapping(value: Any) -> Any:
    """递归脱敏 dict/list：命中敏感键名 → 整值掩码；字符串值走正则脱敏。"""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if str(key).lower() in _REDACT_KEYS:
                out[key] = _MASK
            else:
                out[key] = redact_mapping(item)
        return out
    if isinstance(value, list):
        return [redact_mapping(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_mapping(item) for item in value)
    return redact(value)
