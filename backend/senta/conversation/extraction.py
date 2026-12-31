"""自然语言 → 结构化上下文提取（SDA-CONV-001）。

模型可用时走 ModelGateway.structured_extract；不可用时走规则提取器（离线可用）。
规则提取保守：全部标记为待确认，禁止把推测当事实。
"""

from __future__ import annotations

import re
from typing import Any

from senta.conversation.schemas import ExtractionItem, ExtractionResult
from senta.core.hashing import stable_hash
from senta.domain.context import (
    Goal, Preference, PreferenceKind, Constraint, ConstraintKind, Unknown, Option,
    Fact, StatementKind,
)

# ---- 规则模式（中文优先，保守匹配）----
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_NUM_UNIT = {"百": 100, "千": 1000, "万": 10000, "亿": 10**8}
_NUM_TOKEN = r"[0-9一二两三四五六七八九十百千万\.]+"
_BUDGET_RE = re.compile(
    r"(?:预算|费用|花费|成本)[^。；，,]{0,12}?(不超过|最多|以内|上限|控制在?)\s*(" + _NUM_TOKEN + r")\s*(万|千|元|块)?"
)
_TIME_RE = re.compile(
    r"(?:时间|工期|周期|期限)[^。；，,]{0,12}?(不超过|最多|以内|至少)\s*(" + _NUM_TOKEN + r")\s*(周|天|个月|月|日)?"
)
_MUST_RE = re.compile(r"(必须|一定要|不能|不得|不可|务必)")
_BEST_RE = re.compile(r"(最好|尽量|倾向于?|偏好|更喜欢|看重|重要的是?|关键是?)")
_GOAL_RE = re.compile(r"(?:目标是?|我想|我希望|我要|需要解决?|要)")
_UNKNOWN_RE = re.compile(r"(不确定|不知道|还没定|尚未确定|待确认|不清楚|没想好)")
_OPTION_SPLIT_RE = re.compile(r"(?:方案|选项)\s*([A-Ca-cＡ-Ｃ１-３一二三])")
_EMOTION_RE = re.compile(r"(纠结|焦虑|担心|着急|压力|迷茫|犹豫|烦)")


def _cn_number(token: str) -> float | None:
    """解析中文/阿拉伯数字（支持 一万、三千、1.5万、5000）。"""
    token = token.strip()
    if not token:
        return None
    try:
        return float(token)
    except ValueError:
        pass
    total, section, number = 0.0, 0.0, 0
    for ch in token:
        if ch in _CN_DIGITS:
            number = _CN_DIGITS[ch]
        elif ch in _NUM_UNIT:
            unit = _NUM_UNIT[ch]
            if unit >= 10000:
                section = (section + number) * unit
                total += section
                section, number = 0.0, 0
            else:
                section += (number if number else 1) * unit
                number = 0
        else:
            return None
    return total + section + number


def _unit_multiplier(unit: str | None) -> float:
    if unit in ("万",):
        return 10000.0
    if unit in ("千",):
        return 1000.0
    return 1.0


def rule_extract(text: str) -> ExtractionResult:
    """无模型的保守规则提取。产出全部为候选，需用户确认后才进入决策上下文。"""
    items: list[ExtractionItem] = []

    match = _BUDGET_RE.search(text)
    if match:
        op, value, unit = match.groups()
        parsed_value = _cn_number(value)
        if parsed_value is not None:
            items.append(
                ExtractionItem(
                    kind="constraint",
                    statement=f"预算{op}{value}{unit or '元'}",
                    detail={
                        "constraint_kind": ConstraintKind.HARD.value,
                        "check": {"attribute": "budget", "op": "<=", "value": parsed_value * _unit_multiplier(unit)},
                    },
                    confidence=0.7,
                )
            )
    match = _TIME_RE.search(text)
    if match:
        op, value, unit = match.groups()
        parsed_value = _cn_number(value)
        if parsed_value is not None:
            items.append(
                ExtractionItem(
                    kind="constraint",
                    statement=f"时间{op}{value}{unit or '天'}",
                    detail={
                        "constraint_kind": ConstraintKind.HARD.value,
                        "check": {"attribute": "weeks", "op": "<=", "value": parsed_value},
                    },
                    confidence=0.6,
                )
            )
    if _MUST_RE.search(text):
        for sentence in re.split(r"[。；！!？?\n]", text):
            if _MUST_RE.search(sentence) and sentence.strip():
                items.append(
                    ExtractionItem(
                        kind="constraint",
                        statement=sentence.strip()[:80],
                        detail={"constraint_kind": ConstraintKind.HARD.value},
                        confidence=0.5,
                    )
                )
                break
    if _BEST_RE.search(text):
        for sentence in re.split(r"[。；！!？?\n]", text):
            if _BEST_RE.search(sentence) and sentence.strip():
                items.append(
                    ExtractionItem(
                        kind="preference",
                        statement=sentence.strip()[:80],
                        detail={"soft": True},
                        confidence=0.5,
                    )
                )
                break
    match = _GOAL_RE.search(text)
    if match:
        start = match.start()
        statement = text[start : start + 60].strip("，。； ")
        items.append(ExtractionItem(kind="goal", statement=statement, confidence=0.5))

    for _ in _UNKNOWN_RE.finditer(text):
        items.append(
            ExtractionItem(
                kind="unknown",
                statement="存在未确定信息（用户自述）",
                detail={"blocking": False},
                confidence=0.6,
            )
        )
        break

    option_labels = _OPTION_SPLIT_RE.findall(text)
    if option_labels:
        items.append(
            ExtractionItem(
                kind="option",
                statement=f"检测到 {len(option_labels)} 个候选方案标签：{option_labels}",
                detail={"labels": option_labels},
                confidence=0.6,
            )
        )

    clarifications: list[str] = []
    if not any(i.kind == "goal" for i in items):
        clarifications.append("你最想达成的是什么？请用一句话说明目标。")
    if not any(i.kind == "constraint" for i in items):
        clarifications.append("有哪些硬性限制（预算、时间、人力）？")
    if not any(i.kind == "option" for i in items):
        clarifications.append("目前有哪些候选方案？至少两个才能比较。")
    if any(i.kind == "unknown" for i in items):
        clarifications.append("有哪些还没确定的信息？它会影响最终选择吗？")

    emotional = ""
    if _EMOTION_RE.search(text):
        emotional = "听起来这件事让你有些纠结，我们先把它拆清楚再决定。"

    return ExtractionResult(
        problem=text[:120] if any(i.kind in ("goal", "option") for i in items) else None,
        items=items,
        clarifications=clarifications,
        emotional_note=emotional,
    )


class Extractor:
    """模型优先、规则兜底的提取器。"""

    def __init__(self, gateway=None) -> None:
        self.gateway = gateway

    def extract(self, text: str, use_model: bool = True) -> tuple[ExtractionResult, str]:
        """返回 (结果, 来源: model | rule)。"""
        if use_model and self.gateway is not None:
            from senta.conversation.schemas import ExtractionResult as Schema

            parsed, _response = self.gateway.chat(
                capability="structured_extract",
                messages=[
                    {"role": "system", "content": "你是决策上下文提取器。只输出 JSON，字段：problem/items/clarifications/emotional_note。"},
                    {"role": "user", "content": text},
                ],
                json_schema=Schema.model_json_schema(),
                validator=Schema,
                degrade_to=lambda: rule_extract(text).model_dump(mode="json"),
            )
            if parsed:
                try:
                    return Schema.model_validate(parsed), "model"
                except Exception:
                    pass
        return rule_extract(text), "rule"


def _candidate_id(source_prefix: str, item: ExtractionItem) -> str:
    """以消息来源和内容构造稳定 ID，绝不依赖本次提取列表的索引位置。"""
    digest = stable_hash({
        "source": source_prefix,
        "kind": item.kind,
        "statement": item.statement.strip(),
        "detail": item.detail,
    })[:16]
    return f"{source_prefix}:{digest}"


def _explicit_option_fields(item: ExtractionItem, source_text: str) -> tuple[dict, str]:
    """只保留能在本轮用户原文中找到值的 option 字段，防止模型臆造属性。"""
    attributes: dict = {}
    raw_attributes = item.detail.get("attributes")
    if isinstance(raw_attributes, dict) and source_text:
        for key, value in raw_attributes.items():
            if not isinstance(key, str) or not isinstance(value, (str, int, float, bool)):
                continue
            candidates = {str(value)}
            if isinstance(value, float) and value.is_integer():
                candidates.add(str(int(value)))
            if any(candidate and candidate in source_text for candidate in candidates):
                attributes[key] = value
    description = item.detail.get("description", "")
    if not isinstance(description, str) or not description.strip() or description.strip() not in source_text:
        description = ""
    return attributes, description


def items_to_context_objects(
    items: list[ExtractionItem], source_prefix: str, source_text: str = "",
    evidence_ids: list[str] | None = None,
) -> dict[str, list]:
    """把提取条目转为待确认的领域对象（全部带来源标记，等待用户确认）。

    ``evidence_ids`` 是这条消息携带的原件：派生事实必须同时记住"从哪条消息
    说的"和"依据哪份原件"。只记消息编号会让撤回原件时找不到依赖。
    """
    goals, preferences, constraints, unknowns, options, facts = [], [], [], [], [], []
    for item in items:
        item_id = _candidate_id(source_prefix, item)
        if item.kind == "goal":
            goals.append(Goal(goal_id=item_id, statement=item.statement, source="extractor"))
        elif item.kind == "preference":
            preferences.append(
                Preference(
                    preference_id=item_id,
                    dimension=item.detail.get("dimension", "value"),
                    weight=item.detail.get("weight", 0.0),
                    direction=item.detail.get("direction", "max"),
                    kind=PreferenceKind.INFERRED,
                    source="extractor",
                    confidence=item.confidence,
                )
            )
        elif item.kind == "constraint":
            kind = ConstraintKind(item.detail.get("constraint_kind", "hard"))
            constraints.append(
                Constraint(
                    constraint_id=item_id, kind=kind, statement=item.statement,
                    check=item.detail.get("check"), source="extractor", confidence=item.confidence,
                )
            )
        elif item.kind == "unknown":
            unknowns.append(
                Unknown(unknown_id=item_id, question=item.statement,
                        blocking=bool(item.detail.get("blocking", False)))
            )
        elif item.kind == "option":
            attributes, description = _explicit_option_fields(item, source_text)
            options.append(
                Option(
                    option_id=item_id, name=item.detail.get("name", item.statement)
                    if isinstance(item.detail.get("name", item.statement), str) else item.statement,
                    description=description, attributes=attributes, source="extractor",
                    provenance={
                        "candidate_status": "pending_confirmation",
                        "source_ids": [source_prefix, *(evidence_ids or [])],
                        "content_hash": item_id.rsplit(":", 1)[-1],
                    },
                )
            )
        elif item.kind == "fact":
            facts.append(
                Fact(
                    fact_id=item_id, statement=item.statement, kind=StatementKind.FACT,
                    # 聊天来源指向真实消息 + 该消息携带的原件（不信任模型自报的任意 ID）。
                    source_ids=[source_prefix, *(evidence_ids or [])],
                    confidence=item.confidence,
                )
            )
    return {"goals": goals, "preferences": preferences, "constraints": constraints,
            "unknowns": unknowns, "options": options, "facts": facts}
