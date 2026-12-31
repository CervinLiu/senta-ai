"""审议提示词构建（SDA-DEL-003）。

真实模型从提示词的 CONTEXT_JSON 读取全部审议输入；
离线人格 Mock 从 ModelRequest.metadata["deliberation"] 读取同一份结构化数据。
两条通道内容一致，保证 Mock 与真实模型行为可比。
"""

from __future__ import annotations

import json

RESPONSE_SCHEMA: dict = {
    "type": "object",
    "required": ["stance", "reasoning"],
    "properties": {
        "stance": {"type": "string", "enum": ["support", "oppose", "abstain"]},
        "top_option_id": {"type": ["string", "null"]},
        "scores": {"type": "object"},
        "reasoning": {"type": "array", "items": {"type": "string"}},
        "concerns": {"type": "array", "items": {"type": "string"}},
    },
}

def validate_response(parsed: object) -> list[str]:
    """本地校验深审响应结构，返回错误列表（空表示合格）。

    schema 发给供应商只算"请求了结构"，不保证对方照做；不在这里校验，
    坏响应会以空 stance / 乱 top_option_id 混进投票，进而影响综合结论。
    """
    if not isinstance(parsed, dict) or not parsed:
        return ["响应不是非空 JSON 对象"]
    errors: list[str] = []
    stance = parsed.get("stance")
    if stance not in {"support", "oppose", "abstain"}:
        errors.append("stance 缺失或不在 support/oppose/abstain")
    reasoning = parsed.get("reasoning")
    if not isinstance(reasoning, list) or not reasoning or not all(
        isinstance(item, str) for item in reasoning
    ):
        errors.append("reasoning 必须是非空字符串数组")
    top = parsed.get("top_option_id", None)
    if top is not None and not isinstance(top, str):
        errors.append("top_option_id 必须是字符串或 null")
    scores = parsed.get("scores", None)
    if scores is not None and not isinstance(scores, dict):
        errors.append("scores 必须是对象")
    return errors


_ROLE_INSTRUCTIONS = {
    "perspective": "你是群体决策中的一个合成视角。请基于给定的人格变量与维度权重，对候选方案独立评分并给出立场。",
    "reviewer_adversarial": "你是反方审查者。请对当前领先方案提出最强反对意见，指出其证据弱点与失效条件。",
    "reviewer_facts": "你是事实审查者。请核对各选项属性陈述与已知事实，区分已证实与未证实内容，不得臆造。",
    "reviewer_constraints": "你是约束审查者。请逐项核对硬约束。缺失数据只标记待确认，不等于违规，不得据此淘汰。",
    "reviewer_risk": "你是风险审查者。请独立评估各方案风险，识别最高风险项。",
    "reviewer_user_interest": "你是用户利益代表。你不代表任何合成人格，只从真实用户利益出发等权评估。",
}

_ROUND_INSTRUCTIONS = {
    1: "第一轮（隔离）：你只能看到决策上下文，看不到其他视角的结论。请独立给出立场。",
    2: "第二轮（互审）：你会看到其他视角的结构化摘要。请复核自己的结论，可改判但必须说明理由。",
    3: "第三轮（角色审查）：请按你的角色职责独立审查，只输出你视角的发现。",
}


def build_messages(payload: dict) -> list[dict]:
    """把审议输入打包成 OpenAI 风格消息列表（CONTEXT_JSON 嵌入）。"""
    role = str(payload.get("role", "perspective"))
    round_no = int(payload.get("round", 1))
    persona = payload.get("persona") or {}
    context = {
        "problem": payload.get("problem", ""),
        "options": payload.get("options", []),
        "constraints": payload.get("constraints", []),
        "facts": payload.get("facts", []),
        "preferences": payload.get("preferences", []),
        "unknowns": payload.get("unknowns", []),
        "round": round_no,
        "role": role,
        "persona": persona,
    }
    if round_no == 2:
        context["other_perspectives"] = payload.get("others", [])
        context["own_previous"] = payload.get("own", {})
    if round_no == 3:
        context["leader_option_id"] = payload.get("leader_option_id")
    system = (
        "你是 Senta D Agent（SDA）群体决策审议中的一个模型实例。"
        + _ROLE_INSTRUCTIONS.get(role, _ROLE_INSTRUCTIONS["perspective"])
        + _ROUND_INSTRUCTIONS.get(round_no, "")
        + "只输出 JSON，遵循给定 Schema。"
    )
    user = "审议输入（CONTEXT_JSON）：\n" + json.dumps(context, ensure_ascii=False, indent=2)
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]
