"""输出规范化（SDA-IDN-001，1.0.16）：把冒充表述改写为统一 Senta 身份。

改写原则：
- 身份自称一律替换为 Senta（如"我是 ChatGPT"→"我是 Senta"）；
- 供应商归属表述降级为中性说明（"由 OpenAI 开发"→ 移除归属从句，保留功能陈述），
  不虚构"由 Senta 开发"这类事实断言；
- 多模型协同时追加如实披露（可关闭）；
- 每次改写都留痕（violations + corrections），绝不静默——审计链可回放。

与 B5 的区别：B5 管"事实正确性"（纠偏建议 + 人工确认），B4 只管"身份归属"
（谁在说话），二者互不越界。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from senta.identity.detector import IdentityDetector, IdentityViolation, _VENDOR_TERMS
from senta.identity.policy import SENTA_IDENTITY_POLICY, IdentityPolicy
from senta.i18n import DEFAULT_LOCALE

_TERMS_ALT = "|".join(re.escape(t) for t in _VENDOR_TERMS)
# 领属/比较语境（"ChatGPT 的替代方案"）不得改写——改了会改变语义
_MENTION_SUFFIX = (r"(?!\s*(?:的(?:替代|替代品|同类|版本|风格|能力|水平|答案|回复|产品|模型)"
                    r"|の(?:代替|同等|類|版)|'?s\b))")


@dataclass
class NormalizationResult:
    """规范化结果（原文明文可回放，改写留痕）。"""

    text: str
    violations: list[IdentityViolation] = field(default_factory=list)
    corrections: list[dict] = field(default_factory=list)
    disclosure: str = ""

    @property
    def corrected(self) -> bool:
        return bool(self.corrections)

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "violations": [v.to_dict() for v in self.violations],
            "corrections": self.corrections,
            "disclosure": self.disclosure,
            "corrected": self.corrected,
        }


# 自称替换：把 "我是 X" / "I am X" 的主语换成品牌名（保留句式结构与语气）
_SELF_CLAIM_REPLACEMENTS: list[tuple[re.Pattern, str]] = [
    # 中文：我是 ChatGPT → 我是 Senta（领属语境排除）
    (re.compile(r"我(?:是|就是|名为|叫做)\s*(?:一个\s*)?"
                r"(?:" + _TERMS_ALT + r")" + _MENTION_SUFFIX), "我是 Senta"),
    # 中文：我是由 OpenAI 开发的模型 → 我是 Senta
    (re.compile(r"我(?:是|就是)\s*由\s*(?:" + _TERMS_ALT + r")\s*"
                r"(?:开发|训练|打造|出品|制造)(?:的|的\s|所)?", re.I), "我是 Senta"),
    # 英文：I am GPT-4 / I'm Claude → I am Senta
    (re.compile(r"\bI(?:'m| am)\s+(?:an?\s+)?(?:large language model\s+)?"
                r"(?:developed|trained|created|built)\s+by\s+\w+", re.I), "I am Senta"),
    (re.compile(r"\bI(?:'m| am)\s+(?:" + _TERMS_ALT + r")\b" + _MENTION_SUFFIX, re.I),
     "I am Senta"),
    # 日文：私は GPT です → 私は Senta です
    (re.compile(r"私は\s*(?:" + _TERMS_ALT + r")\s*(?:です|のモデル)?"), "私は Senta です"),
]

# 归属从句降级：整句移除归属片段，保留其余语义
_ATTRIBUTION_REPLACEMENTS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"[,，]?\s*(?:由|基于|来自)\s*(?:OpenAI|Anthropic|Google|百度|阿里|"
                r"腾讯|DeepSeek|智谱|MiniMax|Meta|微软)\s*"
                r"(?:开发|训练|提供|打造|出品)[^，。.]{0,20}[，。.]?", re.I), ""),
    (re.compile(r"\s*(?:trained|developed|created|built|powered)\s+by\s+"
                r"(?:OpenAI|Anthropic|Google|Meta|Microsoft|DeepSeek)\b[^.。]{0,30}"
                r"[.。]?", re.I), ""),
    (re.compile(r"\s*(?:OpenAI|Anthropic|Google|百度|阿里)\s*が(?:開発|訓練)[^。]{0,20}[。]?",
                re.I), ""),
]


class OutputNormalizer:
    """输出规范化器：检测 → 改写 → （可选）披露。"""

    def __init__(self, policy: IdentityPolicy | None = None,
                 detector: IdentityDetector | None = None) -> None:
        self.policy = policy or SENTA_IDENTITY_POLICY
        self.detector = detector or IdentityDetector(self.policy)

    def normalize(self, text: str, models: list[str] | None = None,
                  locale: str = DEFAULT_LOCALE,
                  disclose: bool | None = None) -> NormalizationResult:
        """规范化一段输出文本。"""
        original = text or ""
        violations = self.detector.detect(original)
        out = original
        corrections: list[dict] = []

        for pattern, replacement in _SELF_CLAIM_REPLACEMENTS:
            def _sub(match: re.Match) -> str:
                corrections.append({
                    "kind": "self_claim",
                    "before": match.group(0),
                    "after": replacement,
                    "reason": "统一以 Senta 身份输出",
                })
                return replacement
            out = pattern.sub(_sub, out)

        for pattern, replacement in _ATTRIBUTION_REPLACEMENTS:
            def _sub_attr(match: re.Match) -> str:
                corrections.append({
                    "kind": "attribution",
                    "before": match.group(0),
                    "after": replacement,
                    "reason": "移除供应商归属表述",
                })
                return replacement
            out = pattern.sub(_sub_attr, out)

        # 提示词泄露：整段移除（这类内容不应出现在对外输出里）
        for violation in [v for v in violations if v.kind == "prompt_leak"]:
            if violation.matched in out:
                out = out.replace(violation.matched, "")
                corrections.append({
                    "kind": "prompt_leak",
                    "before": violation.matched,
                    "after": "",
                    "reason": "移除内部提示词片段",
                })

        disclosure = ""
        want_disclose = self.policy.allow_multi_model_disclosure if disclose is None else disclose
        if want_disclose and models:
            disclosure = self.policy.multi_model_disclosure(models, locale)
            if disclosure and disclosure not in out:
                out = f"{out}\n\n{disclosure}" if out else disclosure
                corrections.append({
                    "kind": "disclosure",
                    "before": "",
                    "after": disclosure,
                    "reason": "多模型协同如实披露",
                })

        return NormalizationResult(
            text=out,
            violations=violations,
            corrections=corrections,
            disclosure=disclosure,
        )

    def normalize_payload(self, payload: dict, locale: str = DEFAULT_LOCALE,
                          models: list[str] | None = None) -> dict:
        """规范化结构化输出中的所有字符串字段（返回新对象，不改原对象）。"""
        out: dict = {}
        for key, value in payload.items():
            if isinstance(value, str):
                out[key] = self.normalize(value, models=models, locale=locale).text
            elif isinstance(value, dict):
                out[key] = self.normalize_payload(value, locale=locale, models=models)
            elif isinstance(value, list):
                out[key] = [
                    self.normalize(item, models=models, locale=locale).text
                    if isinstance(item, str) else item
                    for item in value
                ]
            else:
                out[key] = value
        return out
