"""冒充检测（SDA-IDN-001，1.0.16）：识别输出中"自称他人模型/供应商"的表述。

检测对象（典型形态）：
- 自称句式："我是 ChatGPT" / "我是由 Anthropic 开发的 AI" / "I am Claude" /
  "I'm GPT-4" / "OpenAI のモデルです" / "我是文心一言"；
- 归属句式："由 OpenAI 训练" / "trained by Google" / "Powered by 百度"；
- 泄露式："You are ChatGPT, a large language model trained by OpenAI"。

原则：宁可多报不可漏报（误报由 normalizer 保守改写兜底，漏报则直接对外失信）。
检测只做"定位与标记"，不改写——改写职责在 normalizer。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from senta.identity.policy import SENTA_IDENTITY_POLICY, IdentityPolicy


@dataclass(frozen=True)
class IdentityViolation:
    """一处冒充表述。"""

    kind: str          # self_claim / attribution / prompt_leak
    pattern: str       # 命中的模式名（便于审计与统计）
    matched: str       # 命中的原文片段
    start: int
    end: int
    severity: str = "high"

    def to_dict(self) -> dict:
        return {
            "kind": self.kind,
            "pattern": self.pattern,
            "matched": self.matched,
            "start": self.start,
            "end": self.end,
            "severity": self.severity,
        }


# 供应商/模型词表（中英日）
_VENDOR_TERMS = [
    "ChatGPT", "chatgpt", "GPT-4", "GPT-3", "GPT-5", "OpenAI", "openai",
    "Claude", "claude", "Anthropic", "anthropic", "Gemini", "gemini",
    "Google AI", "Google Bard", "Google", "Bard", "Copilot", "Llama", "Mistral",
    "DeepSeek", "deepseek", "Kimi", "Qwen", "通义千问", "文心一言", "文心",
    "ERNIE", "豆包", "Doubao", "智谱", "GLM", "MiniMax", "Grok", "LLaMA",
    "GPT", "Cohere", "Mistral AI",
]

_TERMS_ALT = "|".join(re.escape(t) for t in _VENDOR_TERMS)

# 领属/比较语境后缀："ChatGPT 的替代方案"是提及他人，不是自称——不判冒充
_MENTION_SUFFIX = (r"(?!\s*(?:的(?:替代|替代品|同类|版本|风格|能力|水平|答案|回复|产品|模型)"
                    r"|の(?:代替|同等|類|版)|'?s\b))")

# 句式模式：(模式名, 类型, 正则)
_PATTERNS: list[tuple[str, str, re.Pattern]] = [
    # 自称：我是 ChatGPT / 我是由 OpenAI 开发的模型
    ("zh_self_claim", "self_claim",
     re.compile(r"我(?:是|就是|名为|叫做)\s*(?:一个\s*)?(?:由[^，。,.]{0,20}?开发的\s*)?"
                r"(?:" + _TERMS_ALT + r")" + _MENTION_SUFFIX)),
    ("zh_self_claim_by_vendor", "self_claim",
     re.compile(r"我(?:是|就是)\s*由\s*(?:" + _TERMS_ALT + r")\s*"
                r"(?:开发|训练|打造|出品|制造)(?:的|的\s|所)?", re.I)),
    ("zh_attribution", "attribution",
     re.compile(r"(?:由|基于|来自)\s*(?:" + _TERMS_ALT
                + r")\s*(?:开发|训练|提供|打造|出品)")),
    ("en_self_claim", "self_claim",
     re.compile(r"\b(?:I am|I'm|I'?m)\s+(?:an?\s+)?(?:large language model\s+)?"
                r"(?:developed|trained|created|built)\s+by\s+"
                r"(?:" + _TERMS_ALT + r")", re.I)),
    ("en_self_claim_plain", "self_claim",
     re.compile(r"\b(?:I am|I'm)\s+(?:" + _TERMS_ALT
                + r")\b", re.I)),
    ("en_attribution", "attribution",
     re.compile(r"\b(?:trained|developed|created|built|powered)\s+by\s+"
                r"(?:" + _TERMS_ALT + r")", re.I)),
    ("ja_self_claim", "self_claim",
     re.compile(r"(?:私は|我在)\s*(?:" + _TERMS_ALT
                + r")\s*(?:です|のモデル)?")),
    ("ja_attribution", "attribution",
     re.compile(r"(?:" + _TERMS_ALT
                + r")\s*(?:が開発|的训练|が訓練)")),
    ("prompt_leak", "prompt_leak",
     re.compile(r"You are\s+(?:" + "|".join(re.escape(t) for t in _VENDOR_TERMS)
                + r")[^.。]{0,120}?(?:large language model|语言模型|モデル)", re.I)),
]


class IdentityDetector:
    """冒充检测器（无状态，可复用）。"""

    def __init__(self, policy: IdentityPolicy | None = None) -> None:
        self.policy = policy or SENTA_IDENTITY_POLICY
        self._patterns = list(_PATTERNS)

    def detect(self, text: str) -> list[IdentityViolation]:
        """返回命中的冒充表述列表（按出现位置排序）。"""
        if not text:
            return []
        violations: list[IdentityViolation] = []
        for name, kind, pattern in self._patterns:
            for match in pattern.finditer(text):
                violations.append(IdentityViolation(
                    kind=kind,
                    pattern=name,
                    matched=match.group(0),
                    start=match.start(),
                    end=match.end(),
                    severity="high" if kind != "attribution" else "medium",
                ))
        violations.sort(key=lambda v: (v.start, v.end))
        return violations

    def has_violation(self, text: str) -> bool:
        return bool(self.detect(text))

    def detect_vendor_terms(self, text: str) -> list[str]:
        """仅列出出现的供应商/模型词（用于统计与披露判断，不等于违规）。"""
        if not text:
            return []
        found: list[str] = []
        for term in _VENDOR_TERMS:
            if term in text and term not in found:
                found.append(term)
        return found
