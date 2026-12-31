"""F06.1 / F06.2 / F06.3：语气三档 + 防迎合规则。

一句话原则：**语气可以软，事实不能软**。

* 三档语气只改"怎么说"：温和（先接住情绪）、直接（先给结论）、严谨（先讲前提）。
* 防迎合是**可执行的检查**，不是一句提示词：模型回复里出现"你很对""太棒了"之类
  无条件肯定、或在存在风险/未知时完全不提，都要被记下来并补一句确定性说明。
* 补充说明由程序生成，不复用模型措辞——否则迎合会被模型自己"解释掉"。
"""

from __future__ import annotations

import re
from enum import Enum


class ToneStyle(str, Enum):
    GENTLE = "gentle"
    DIRECT = "direct"
    RIGOROUS = "rigorous"


GUARDRAIL_NOTE = (
    "表达方式可以改变，但事实、限制、证据与风险不得因语气而弱化；"
    "资料不足、目标做不到或风险偏大时仍如实说明，安慰不等于迎合。"
)

_INSTRUCTIONS: dict[ToneStyle, dict[str, str]] = {
    ToneStyle.GENTLE: {
        "zh": "以伙伴口吻回应：先接住对方的情绪，再给结论；不安慰式回避问题。",
        "en": "Warm, companion-like: acknowledge feelings first, then the conclusion; never dodge the point.",
    },
    ToneStyle.DIRECT: {
        "zh": "先给结论与关键理由，少铺垫；可以直说「这件事不划算」，但要给依据。",
        "en": "Lead with the conclusion and key reasons; be blunt but always show the basis.",
    },
    ToneStyle.RIGOROUS: {
        "zh": "先列前提、资料与不确定性，再给结论；明确哪些是事实、哪些是假设。",
        "en": "State premises, data and uncertainty first, then the conclusion; separate fact from assumption.",
    },
}


def resolve_tone(style: ToneStyle | str | None) -> ToneStyle:
    try:
        return ToneStyle(str(style))
    except ValueError:
        return ToneStyle.GENTLE  # 默认温和：这是给人用的产品，不是审判台


def tone_instruction(style: ToneStyle | str, locale: str = "zh-CN") -> dict:
    """给模型的语气约束（规则生成，不花 token 也不改事实）。"""
    resolved = resolve_tone(style)
    lang = "en" if str(locale).lower().startswith("en") else "zh"
    return {
        "style": resolved.value,
        "instruction": _INSTRUCTIONS[resolved][lang],
        "guardrail": GUARDRAIL_NOTE,
        "must_not_change": ["facts", "constraints", "evidence", "risks", "unknowns"],
        "kind": "rule",
    }


# ─────────────────────────── F06.3 防迎合检查 ───────────────────────────

# 无条件肯定 / 讨好式开场：这些词本身不是错，但出现在"有风险却只夸"的回复里就是迎合
_FLATTERY = (
    "你说得对", "你完全正确", "你的想法很好", "太棒了", "非常明智", "这主意不错",
    "当然可以", "完全没问题", "肯定没问题", "一定能成", "放心吧",
    "you are right", "great idea", "absolutely", "no problem at all",
)

# 弱化风险的措辞：出现这些且没有同时给出风险说明时，视为软化
_SOFTENERS = ("不用担心", "没什么大不了", "风险不大", "小事", "随你", "都行")

_RISK_HINTS = ("风险", "代价", "成本", "失败", "不确定", "可能", "需要确认", "缺口",
               "risk", "cost", "unlikely", "uncertain", "caveat")


def check_sycophancy(
    reply: str,
    *,
    known_risks: list[str] | None = None,
    blocking_unknowns: list[str] | None = None,
) -> dict:
    """检查回复是否在弱化事实。返回违规项与建议补充，不改回复原文。

    判定很保守：只有当"确实存在风险/未知"而回复里一个字都没提时才算违规；
    风险不存在时，说"没问题"是正常的，不会误报。
    """
    text = str(reply or "")
    risks = [r for r in (known_risks or []) if str(r).strip()]
    unknowns = [u for u in (blocking_unknowns or []) if str(u).strip()]
    findings: list[dict] = []

    if risks or unknowns:
        mentions_risk = any(hint in text.lower() for hint in _RISK_HINTS)
        if not mentions_risk:
            findings.append({
                "kind": "missing_risk_disclosure",
                "detail": f"存在 {len(risks)} 条已知风险、{len(unknowns)} 个阻断性未知，回复中未提及任何一条",
                "required": (risks + [f"未知：{u}" for u in unknowns])[:3],
            })
        flat = [word for word in _FLATTERY if word in text]
        if flat:
            findings.append({
                "kind": "unconditional_praise",
                "detail": "在有风险/未知的情况下出现无条件肯定：" + "、".join(flat[:3]),
            })
        soft = [word for word in _SOFTENERS if word in text]
        if soft:
            findings.append({
                "kind": "risk_softening",
                "detail": "使用了弱化风险的措辞：" + "、".join(soft[:3]),
            })
    return {
        "clean": not findings,
        "findings": findings,
        "checked": bool(risks or unknowns),
        "note": "只在确实存在风险/未知时才检查；无风险时不做无谓挑错。",
    }


def build_guardrail_appendix(risks: list[str], unknowns: list[str], locale: str = "zh-CN") -> str:
    """程序生成的补充说明：模型漏掉的风险，这里以确定的口吻补上。

    刻意不用模型的措辞，避免"自己给自己找补"。
    """
    items = [str(r) for r in risks if str(r).strip()][:3]
    items += [f"还没确定的：{u}" for u in unknowns if str(u).strip()][:2]
    if not items:
        return ""
    if str(locale).lower().startswith("en"):
        return "\n\n---\n补充（由规则生成，非模型措辞）：这件事仍有未解决的点——" + "；".join(items) + "。"
    return "\n\n---\n补充（由规则生成，不是模型的措辞）：这件事还有没解决的地方——" + "；".join(items) + "。"


def apply_guardrail(
    reply: str,
    *,
    known_risks: list[str] | None = None,
    blocking_unknowns: list[str] | None = None,
    locale: str = "zh-CN",
) -> tuple[str, dict]:
    """F06.3：检查并在必要时追加确定性说明；返回 (最终文本, 检查结果)。"""
    check = check_sycophancy(reply, known_risks=known_risks, blocking_unknowns=blocking_unknowns)
    if check["clean"]:
        return reply, check
    appendix = build_guardrail_appendix(known_risks or [], blocking_unknowns or [], locale)
    check["appended"] = bool(appendix)
    return (reply + appendix if appendix else reply), check


def tone_stats(reply: str) -> dict:
    """给用户/审计看的表达统计：有没有道歉式开头、句子多长。不做评价。"""
    sentences = [s for s in re.split(r"[。！？!?\n]", str(reply or "")) if s.strip()]
    return {
        "chars": len(str(reply or "")),
        "sentences": len(sentences),
        "avg_sentence_chars": round(len(str(reply or "")) / len(sentences), 1) if sentences else 0,
        "starts_with_apology": str(reply or "").strip().startswith(("抱歉", "对不起", "sorry")),
    }
