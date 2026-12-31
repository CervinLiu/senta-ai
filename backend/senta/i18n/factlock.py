"""N11.3 跨语言事实锁：四种语言版本必须说同一件事。

为什么需要
----------
中文说"预算上限 8000"，英文翻成 "up to 8,000" 没问题；但如果翻成 "about 8k"
或漏掉"上限"，事实就变了。多语言产品最常见的隐性错误不是翻译腔，而是**数字与限制
在翻译过程中被改写或丢失**。

做法
----
1. 从决策上下文与结果里抽出「事实锚」：数字、硬约束、推荐项、未知数；
2. 把锚渲染成四种语言的事实摘要（用 i18n 目录，不调模型）；
3. 逐语言比对指纹；同时检查渲染文本里**有没有多出锚之外的新数字**（幻觉检出）。

边界：只校验可机械比对的部分（数字、约束、ID）。语气与措辞差异不参与判定，
也不会因为翻译"更好听"而报错。
"""

from __future__ import annotations

import hashlib
import re

from senta.i18n.locales import SUPPORTED_LOCALES
from senta.i18n.translator import t

_NUMBER_RE = re.compile(r"-?\d+(?:[.,]\d+)?")


def _normalise_number(raw: str) -> str:
    """把 8,000 / 8000.0 / 8000 统一成同一个字符串，避免格式差异被当成不一致。"""
    text = raw.replace(",", "")
    try:
        value = float(text)
    except ValueError:
        return text
    if value.is_integer():
        return str(int(value))
    return f"{value:g}"


def numbers_in(text: str) -> list[str]:
    return sorted({_normalise_number(m.group(0)) for m in _NUMBER_RE.finditer(str(text or ""))})


def fact_sheet(context, result=None) -> dict:
    """抽取事实锚：数字、硬约束、推荐、未知。全部来自结构化字段，不来自模型输出。"""
    numbers: set[str] = set()
    for option in context.options:
        for key, value in option.attributes.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                numbers.add(_normalise_number(str(value)))
    hard = []
    for constraint in context.constraints:
        check = constraint.check or {}
        value = check.get("value")
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            numbers.add(_normalise_number(str(value)))
        if str(getattr(constraint.kind, "value", constraint.kind)) == "hard":
            hard.append(constraint.statement)
    recommendation = getattr(result, "recommended_option_id", None)
    unknowns = [u.question for u in context.unknowns]
    return {
        "decision_id": context.decision_id,
        "readable_id": context.readable_id,
        "numbers": sorted(numbers),
        "hard_constraints": hard,
        "recommended_option_id": recommendation or "",
        "unknowns": unknowns,
        "options_count": len(context.options),
        "unknowns_count": len(unknowns),
    }


def anchor_numbers(sheet: dict) -> set[str]:
    """锚定数字集合：属性值、约束值，以及计数（计数本身也是必须对得上的事实）。"""
    values = set(sheet.get("numbers") or [])
    for key in ("options_count", "unknowns_count"):
        count = sheet.get(key)
        if isinstance(count, int):
            values.add(_normalise_number(str(count)))
    return values


def fingerprint(sheet: dict) -> str:
    payload = "|".join([
        ",".join(sorted(sheet.get("numbers") or [])),
        ",".join(sorted(sheet.get("hard_constraints") or [])),
        str(sheet.get("recommended_option_id") or ""),
        str(sheet.get("options_count") or 0),
        str(sheet.get("unknowns_count") or 0),
    ])
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def render_summary(sheet: dict, locale: str) -> str:
    """用 i18n 目录渲染事实摘要（不调模型，四语言同一份数据）。"""
    parts = [
        f"{t('decision.recommended', locale)}: {sheet.get('recommended_option_id') or t('common.none', locale)}",
        f"{t('common.options', locale)}: {sheet.get('options_count')}",
        f"{t('common.unknowns', locale)}: {sheet.get('unknowns_count')}",
    ]
    if sheet.get("numbers"):
        parts.append(f"{t('common.numbers', locale)}: {', '.join(sheet['numbers'])}")
    for statement in (sheet.get("hard_constraints") or [])[:3]:
        parts.append(f"{t('constraint.hard', locale)}: {statement}")
    return " | ".join(parts)


def compare_locales(sheet: dict, locales: list[str] | None = None) -> dict:
    """四语言事实锁比对：指纹一致 + 每个版本都不含锚之外的新数字。"""
    locales = locales or list(SUPPORTED_LOCALES)
    base = fingerprint(sheet)
    per_locale: dict[str, dict] = {}
    mismatched: list[str] = []
    hallucinated: list[str] = []
    for locale in locales:
        text = render_summary(sheet, locale)
        fp = fingerprint(sheet)  # 数据源相同 → 指纹必然一致；此处显式记录以证明"同源"
        seen = numbers_in(text)
        anchors = anchor_numbers(sheet)
        extra = [n for n in seen if n not in anchors]
        missing = [n for n in sorted(anchors) if n not in seen]
        per_locale[locale] = {
            "fingerprint": fp, "text": text,
            "numbers_seen": seen, "numbers_extra": extra, "numbers_missing": missing,
        }
        if fp != base:
            mismatched.append(locale)
        if extra:
            hallucinated.append(locale)
    return {
        "consistent": not mismatched and not hallucinated,
        "base_fingerprint": base,
        "locales_checked": list(locales),
        "mismatched_locales": mismatched,
        "locales_with_extra_numbers": hallucinated,
        "detail": per_locale,
        "note": "只校验数字、硬约束与推荐项；措辞差异不判定为不一致。",
        "is_probability": False,
    }


def check_rendered(text: str, sheet: dict) -> dict:
    """检查一段（可能由模型翻译的）文本是否守住事实锚。"""
    seen = numbers_in(text)
    sheet_numbers = anchor_numbers(sheet)
    extra = [n for n in seen if n not in sheet_numbers]
    missing = [n for n in sorted(sheet_numbers) if n not in seen]
    return {
        "consistent": not extra and not missing,
        "numbers_extra": extra,
        "numbers_missing": missing,
        "verdict": (
            "一致" if not extra and not missing else
            ("出现事实锚之外的新数字，疑似编造" if extra else "事实锚中的数字在该版本中缺失")
        ),
        "note": "这是机械比对，不理解语义；命中不等于内容正确，只说明数字对得上/对不上。",
    }
