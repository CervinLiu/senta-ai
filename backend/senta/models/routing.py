"""N01.1 意图五分类 · N01.3 L0–L3 分级路由 · N01.5 分析/分流分离。

要点
----
* **分流（Router）与分析（TaskAnalyzer）是两件事**：分流只判断"这该走哪条路"，
  不产出答案；分析才拆目标、约束、缺口。两者可共用一个便宜模型，但接口与输出
  必须分开，否则日志里会分不清"判断错了"还是"分析错了"。
* **分级决定要不要花钱**：L0 纯规则不调模型，L1 一个快速模型，L2 主模型 + 审查，
  L3 多角色多轮。大多数消息都该落在 L0/L1，不能让每条消息都启动多模型审议。
* 规则先行、模型补充：规则命中即定；规则不确定时才问模型，模型不可用就如实降级，
  **不把关键词匹配结果说成模型判断**。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class TaskIntent(str, Enum):
    """N01.1：用户在做什么。五类足够，再多就分不干净。"""

    CHAT = "chat"                    # 闲聊 / 倾诉 / 情绪
    ADD_MATERIAL = "add_material"    # 补资料、传文件、给链接
    SIMPLE_QA = "simple_question"    # 简单问题（可一次答完）
    COMPLEX_CHOICE = "complex_choice"  # 复杂选择 / 权衡 / 决策
    EXECUTE = "execute"              # 要求执行外部动作


class TaskTier(int, Enum):
    """N01.3：四级路由。数值即复杂度，调用方只升不降。"""

    L0_RULE = 0
    L1_FAST = 1
    L2_MAIN_REVIEW = 2
    L3_DELIBERATION = 3


# 关键词只用于"高置信度"命中；命中不了交给模型或按保守默认
_INTENT_KEYWORDS: dict[TaskIntent, tuple[str, ...]] = {
    TaskIntent.EXECUTE: ("执行", "帮我做", "发出去", "提交", "下单", "转账", "删除", "报名",
                          "execute", "run", "send"),
    TaskIntent.ADD_MATERIAL: ("上传", "这是资料", "补充一下", "附件", "链接", "这份文件", "截图",
                               "upload", "attach"),
    TaskIntent.COMPLEX_CHOICE: ("选哪个", "纠结", "该不该", "要不要", "比较", "权衡", "拿不准",
                                 "decide", "choose", "should i"),
    TaskIntent.SIMPLE_QA: ("是什么", "怎么理解", "多少钱", "什么时候", "what is", "how much"),
}


@dataclass
class IntentResult:
    intent: TaskIntent
    source: str            # rule | model | fallback
    confidence: str        # high | low | unknown
    signals: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"intent": self.intent.value, "source": self.source,
                "confidence": self.confidence, "signals": self.signals,
                "is_model_judgement": self.source == "model"}


def classify_intent(text: str) -> IntentResult:
    """规则级意图识别：命中即返回，命中不了返回 chat + low（不假装知道）。"""
    t = (text or "").strip().lower()
    if not t:
        return IntentResult(TaskIntent.CHAT, "fallback", "unknown", ["空输入"])
    hits: list[tuple[TaskIntent, str]] = []
    for intent in (TaskIntent.EXECUTE, TaskIntent.ADD_MATERIAL,
                   TaskIntent.COMPLEX_CHOICE, TaskIntent.SIMPLE_QA):
        for keyword in _INTENT_KEYWORDS[intent]:
            if keyword in t:
                hits.append((intent, keyword))
    if not hits:
        return IntentResult(TaskIntent.CHAT, "rule", "low", ["无关键词命中，按闲聊处理"])
    # 越靠前的意图优先级越高（执行 > 补资料 > 复杂选择 > 简单问题）
    order = [TaskIntent.EXECUTE, TaskIntent.ADD_MATERIAL, TaskIntent.COMPLEX_CHOICE, TaskIntent.SIMPLE_QA]
    hits.sort(key=lambda pair: order.index(pair[0]))
    intent, keyword = hits[0]
    return IntentResult(intent, "rule", "high", [f"命中关键词「{keyword}」"])


_ROUTER_PROMPT = (
    "你是分流器，只判断这条消息属于哪一类，**不要回答问题本身**。"
    "类别：chat（闲聊/倾诉）、add_material（提供资料）、simple_question（简单问题）、"
    "complex_choice（需要权衡的选择）、execute（要求执行外部动作）。"
    '只输出 JSON：{"intent": "...", "confidence": "high|low", "why": "不超过20字"}'
)


def classify_intent_with_model(gateway, text: str, *, adapter: str | None = None) -> dict:
    """模型分流；模型不可用或输出不合法时**明确降级**为规则结果。

    返回值里 ``degraded`` 为真表示这是规则结果，不是模型判断。
    """
    rule = classify_intent(text)
    if gateway is None:
        return {**rule.to_dict(), "degraded": True, "degraded_reason": "未配置模型，使用规则分流"}
    try:
        parsed, _response = gateway.chat(
            "fast_chat", [
                {"role": "system", "content": _ROUTER_PROMPT},
                {"role": "user", "content": (text or "")[:2000]},
            ], adapter=adapter, max_tokens=120,
        )
    except Exception as exc:  # 分流失败不影响主流程
        return {**rule.to_dict(), "degraded": True,
                "degraded_reason": f"模型分流不可用（{type(exc).__name__}），使用规则分流"}
    intent = str((parsed or {}).get("intent") or "").strip().lower()
    if intent not in {i.value for i in TaskIntent}:
        return {**rule.to_dict(), "degraded": True,
                "degraded_reason": "模型输出不在五类之内，使用规则分流"}
    return {
        "intent": intent, "source": "model",
        "confidence": str((parsed or {}).get("confidence") or "low"),
        "signals": [str((parsed or {}).get("why") or "")][:1],
        "rule_said": rule.intent.value,
        "agrees_with_rule": rule.intent.value == intent,
        "is_model_judgement": True, "degraded": False,
    }


# ─────────────────────────── N01.3 分级路由 ───────────────────────────

@dataclass
class RouteDecision:
    tier: TaskTier
    model_count: int
    models: list[str]
    requires_review: bool
    requires_confirmation: bool
    reason: str
    intent: str = ""

    def to_dict(self) -> dict:
        return {
            "tier": self.tier.name, "tier_value": int(self.tier.value),
            "model_count": self.model_count, "models": self.models,
            "requires_review": self.requires_review,
            "requires_confirmation": self.requires_confirmation,
            "reason": self.reason, "intent": self.intent,
            "costly": self.model_count > 1,
        }


_TIER_MODELS: dict[TaskTier, tuple[int, bool, bool]] = {
    TaskTier.L0_RULE: (0, False, False),
    TaskTier.L1_FAST: (1, False, False),
    TaskTier.L2_MAIN_REVIEW: (2, True, False),
    TaskTier.L3_DELIBERATION: (3, True, True),
}


def route(
    intent: TaskIntent | str,
    *,
    available_models: list[str] | None = None,
    high_risk: bool = False,
    has_material: bool = False,
) -> RouteDecision:
    """由意图 + 风险 + 资料量决定动员几个模型。只升不降，缺信号从严。"""
    intent = TaskIntent(str(getattr(intent, "value", intent)))
    models = list(available_models or [])
    if intent is TaskIntent.CHAT:
        tier, reason = TaskTier.L1_FAST, "闲聊/倾诉只需要一个快速模型，不需要多角色审议"
    elif intent is TaskIntent.SIMPLE_QA:
        tier, reason = TaskTier.L0_RULE, "能直接用规则或已存资料回答，不必调用模型"
    elif intent is TaskIntent.ADD_MATERIAL:
        tier, reason = TaskTier.L1_FAST, "资料入库以解析为主，必要时一个快速模型辅助"
    elif intent is TaskIntent.COMPLEX_CHOICE:
        tier, reason = TaskTier.L2_MAIN_REVIEW, "需要权衡：主模型比较 + 审查模型挑错"
    else:  # EXECUTE
        tier, reason = TaskTier.L2_MAIN_REVIEW, "执行前需要主模型确认条件，且必须人工确认"
    if high_risk:
        tier = TaskTier.L3_DELIBERATION
        reason = "涉及高风险动作或多方利益，升级为多角色多轮审议"
    elif has_material and tier is TaskTier.L1_FAST and intent is TaskIntent.CHAT:
        tier = TaskTier.L2_MAIN_REVIEW
        reason = "带资料时闲聊也可能涉及判断，升级为主模型 + 审查"

    count, review, confirm = _TIER_MODELS[tier]
    picked = models[:count] if count else []
    short = count and len(picked) < count
    return RouteDecision(
        tier=tier, model_count=len(picked), models=picked,
        requires_review=review, requires_confirmation=confirm or high_risk,
        reason=reason + (f"（可动员 {len(models)} 家，实际 {len(picked)} 家，不足时按现有上限执行）" if short else ""),
        intent=intent.value,
    )


# ─────────────────────────── N01.5 分析 / 分流分离 ───────────────────────────

_ROUTER_ONLY = (
    "只做分流，不分析内容，不给建议。输出 intent/confidence/why。"
)

_ANALYZER_PROMPT = (
    "你是任务分析器。把用户这句话拆成结构化信息，**不回答问题，也不做决定**。"
    '只输出 JSON：{"goal": "一句话目标", "constraints": ["..."], '
    '"missing": ["还缺什么"], "options_mentioned": ["用户提到的方案"], '
    '"needs": ["需要的资料/工具/角色"]}。没有的字段给空数组，不要编造。'
)


_ANALYZER_SCHEMA = {
    "type": "object",
    "properties": {
        "goal": {"type": "string"},
        "constraints": {"type": "array", "items": {"type": "string"}},
        "missing": {"type": "array", "items": {"type": "string"}},
        "options_mentioned": {"type": "array", "items": {"type": "string"}},
        "needs": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["goal"],
}


def router_only() -> dict:
    """N01.5：分流器的职责声明（可在能力页展示，避免两者被混成一个模型）。"""
    return {"role": "router", "prompt": _ROUTER_PROMPT, "constraint": _ROUTER_ONLY,
            "returns_answer": False}


def analyze_task(gateway, text: str, *, adapter: str | None = None) -> dict:
    """N01.5：任务分析（拆目标/约束/缺口），与分流严格分开。"""
    if gateway is None:
        return {"available": False, "reason": "未配置模型，任务分析不可用",
                "goal": "", "constraints": [], "missing": [], "options_mentioned": [], "needs": []}
    try:
        parsed, _response = gateway.chat(
            "structured_extract", [
                {"role": "system", "content": _ANALYZER_PROMPT},
                {"role": "user", "content": (text or "")[:4000]},
            ], json_schema=_ANALYZER_SCHEMA, adapter=adapter, max_tokens=400,
        )
    except Exception as exc:
        return {"available": False, "reason": f"模型分析不可用（{type(exc).__name__}）",
                "goal": "", "constraints": [], "missing": [], "options_mentioned": [], "needs": []}
    data = parsed or {}
    return {
        "available": True, "role": "task_analyzer",
        "goal": str(data.get("goal") or "")[:300],
        "constraints": [str(x)[:200] for x in (data.get("constraints") or [])][:8],
        "missing": [str(x)[:200] for x in (data.get("missing") or [])][:8],
        "options_mentioned": [str(x)[:120] for x in (data.get("options_mentioned") or [])][:8],
        "needs": [str(x)[:120] for x in (data.get("needs") or [])][:8],
        "separated_from_router": True,
    }
