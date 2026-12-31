"""PersonaMockAdapter：离线确定性人格模型（SDA-DEL-002）。

用途：competition 断网演示与单元测试中的"多模型"。每个适配器实例是一个
可区分的模型（mock-a / mock-b / mock-c …），输出由
(人格变量, 选项属性, 轮次, 角色) 确定性决定——同样的输入必得同样的输出，
保证审议可复现。

结构化输入不放在提示词里给真实模型解析，而是放在 ModelRequest.metadata：
  metadata["deliberation"] = {
      "round": 1|2|3, "role": ModelRole 值, "persona": {...},
      "options": [{"option_id", "name", "attributes"}],
      "constraints": [...], "facts": [...],
      "others": [{"perspective_id", "name", "top_option_id", "scores", "concerns"}],
      "leader_option_id": "...",
      "simulate": "timeout" | "fail"   # 测试用故障注入
  }
"""

from __future__ import annotations

import json
import time
from typing import Any

from senta.core.errors import ModelUnavailableError
from senta.decision.scoring import _DEFAULT_DIRECTIONS, _DIMENSION_ALIASES
from senta.models.base import ModelAdapter, ModelRequest, ModelResponse

_MARGIN_ABSTAIN = 0.02   # 首选与次选分差小于该值 → 弃权（无明确立场）
_MARGIN_CLEAR = 0.10     # 分差大于该值 → 互审中不轻易改判


class PersonaMockAdapter(ModelAdapter):
    """确定性人格 Mock 模型。name 形如 persona_a / persona_b（多模型区分）。"""

    supports = {"fast_chat", "deep_reasoning", "review", "long_context", "low_cost", "local_only"}

    def __init__(self, name: str = "persona_a") -> None:
        self.name = name

    # ---------- 主入口 ----------

    def chat(self, request: ModelRequest) -> ModelResponse:
        payload = request.metadata.get("deliberation")
        if not isinstance(payload, dict):
            # 非审议调用：退化为通用 mock 响应
            return self._generic(request)
        simulate = payload.get("simulate")
        if simulate == "fail":
            raise ModelUnavailableError(f"{self.name}: 模拟模型失败")
        if simulate == "timeout":
            time.sleep(float(payload.get("sleep_seconds", 5.0)))

        round_no = int(payload.get("round", 1))
        role = str(payload.get("role", "perspective"))
        if round_no == 1:
            parsed = self._round1_opinion(payload)
        elif round_no == 2:
            parsed = self._round2_cross_review(payload)
        else:
            parsed = self._round3_role_review(payload, role)
        parsed["model_ref"] = self.name
        content = json.dumps(parsed, ensure_ascii=False)
        prompt_text = "\n".join(m.get("content", "") for m in request.messages)
        return ModelResponse(
            content=content, parsed=parsed, model=f"{self.name}-1", adapter=self.name,
            provider="mock-persona",
            input_tokens=max(1, len(prompt_text) // 4),
            output_tokens=max(1, len(content) // 4),
        )

    # ---------- 第一轮：隔离立场 ----------

    def _round1_opinion(self, payload: dict) -> dict:
        persona = payload.get("persona") or {}
        options = payload.get("options") or []
        scores, missing = self._persona_scores(persona, options)
        ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
        if not ranked:
            return {"stance": "abstain", "top_option_id": None, "scores": {},
                    "reasoning": ["无候选选项"], "concerns": missing}
        if missing and all(score == 0.0 for score in scores.values()):
            return {"stance": "abstain", "top_option_id": None, "scores": scores,
                    "reasoning": ["人格维度与选项属性无有效交集，无法评分"],
                    "concerns": missing}
        top_id, top_score = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
        margin = top_score - runner_up
        if margin < _MARGIN_ABSTAIN:
            return {"stance": "abstain", "top_option_id": None, "scores": scores,
                    "reasoning": [f"首选 {top_id} 与次选分差 {margin:.4f} 过小，无明确立场"],
                    "concerns": missing}
        weights = persona.get("dimension_weights") or {}
        reasoning = [
            f"按人格权重 {json.dumps(weights, ensure_ascii=False)} 加权评分",
            f"首选 {top_id} 得分 {top_score:.4f}，领先次选 {margin:.4f}",
        ]
        return {"stance": "support", "top_option_id": top_id, "scores": scores,
                "reasoning": reasoning, "concerns": missing}

    # ---------- 第二轮：互审 ----------

    def _round2_cross_review(self, payload: dict) -> dict:
        persona = payload.get("persona") or {}
        options = payload.get("options") or []
        others = payload.get("others") or []
        own = payload.get("own") or {}
        my_scores = own.get("scores") or self._persona_scores(persona, options)[0]
        my_top = own.get("top_option_id")
        ranked = sorted(my_scores.items(), key=lambda kv: (-kv[1], kv[0]))
        margin = (ranked[0][1] - ranked[1][1]) if len(ranked) > 1 else 1.0

        support_count: dict[str, int] = {}
        for other in others:
            top = other.get("top_option_id")
            if top:
                support_count[top] = support_count.get(top, 0) + 1
        reviews = []
        for other in others:
            agree = other.get("top_option_id") == my_top
            reviews.append({
                "target_perspective_id": other.get("perspective_id"),
                "target_name": other.get("name"),
                "agree": agree,
                "comment": ("结论一致" if agree else
                            f"其首选 {other.get('top_option_id')} 与本视角首选 {my_top} 不同，"
                            f"已在第三轮提交分歧"),
            })

        top_id = my_top
        adopted_from = None
        if my_top and support_count:
            rival, rival_votes = max(support_count.items(), key=lambda kv: (kv[1], kv[0]))
            my_votes = support_count.get(my_top, 0)
            if rival != my_top and rival_votes > my_votes and margin < _MARGIN_CLEAR:
                top_id = rival
                adopted_from = "cross_review"
        return {
            "stance": "support" if top_id else "abstain",
            "top_option_id": top_id,
            "scores": my_scores,
            "reviews": reviews,
            "adopted_from": adopted_from,
            "reasoning": [
                f"互审 {len(others)} 个其他视角；本方首选 {my_top}（分差 {margin:.4f}）",
                ("采纳多数意见改判 " + str(top_id)) if adopted_from else "维持本方判断",
            ],
            "concerns": [],
        }

    # ---------- 第三轮：角色独立审查 ----------

    def _round3_role_review(self, payload: dict, role: str) -> dict:
        options = payload.get("options") or []
        constraints = payload.get("constraints") or []
        facts = payload.get("facts") or []
        if role == "reviewer_adversarial":
            leader = payload.get("leader_option_id") or (options[0].get("option_id") if options else None)
            return {
                "stance": "oppose", "target_option_id": leader,
                "arguments": [
                    f"反方审查：针对领先方案 {leader} 提出反对意见",
                    "要求该方案提供额外证据以支撑其关键假设",
                ],
                "reasoning": ["反方职责：对领先方案做最强反驳"],
                "concerns": [f"领先方案 {leader} 的证据强度不足"],
            }
        if role == "reviewer_facts":
            verified, unverified = [], []
            for option in options:
                for key, value in (option.get("attributes") or {}).items():
                    if key in [str(f.get("statement", ""))[:20] for f in facts] or any(
                        str(key) in str(f.get("statement", "")) for f in facts
                    ):
                        verified.append(f"{option.get('option_id')}.{key}={value}")
                    else:
                        unverified.append(f"{option.get('option_id')}.{key}={value}")
            return {
                "stance": "abstain", "verified": verified, "unverified": unverified,
                "reasoning": [f"核对 {len(options)} 个选项的属性陈述与 {len(facts)} 条事实"],
                "concerns": [f"未获事实支持的属性: {u}" for u in unverified[:3]],
            }
        if role == "reviewer_constraints":
            results = {}
            for option in options:
                attrs = option.get("attributes") or {}
                verdict = "ok"
                for constraint in constraints:
                    # 可执行检查在内嵌 check 字典：{"attribute", "op", "value"}
                    spec = constraint.get("check") or {}
                    attribute = spec.get("attribute")
                    if not attribute:
                        continue
                    if attribute not in attrs:
                        verdict = "missing_data" if verdict == "ok" else verdict
                        continue
                    op = str(spec.get("op", "=="))
                    value = spec.get("value")
                    try:
                        actual = float(attrs[attribute])
                        expected = float(value)
                    except (TypeError, ValueError):
                        continue
                    violated = (
                        (op in ("lte", "<=") and actual > expected)
                        or (op in ("gte", ">=") and actual < expected)
                        or (op in ("lt", "<") and actual >= expected)
                        or (op in ("gt", ">") and actual <= expected)
                        or (op == "eq" and actual != expected)
                    )
                    if violated:
                        verdict = "violation"
                results[option.get("option_id")] = verdict
            return {
                "stance": "abstain", "option_results": results,
                "reasoning": [f"按 {len(constraints)} 条约束逐项核对（缺失≠违规，仅标记）"],
                "concerns": [f"{k}: {v}" for k, v in results.items() if v != "ok"],
            }
        if role == "reviewer_risk":
            risk_scores = {}
            for option in options:
                attrs = option.get("attributes") or {}
                risk = attrs.get("risk")
                if risk is None:
                    risk_scores[option.get("option_id")] = None
                else:
                    risk_scores[option.get("option_id")] = float(risk)
            known = {k: v for k, v in risk_scores.items() if v is not None}
            riskiest = max(known, key=known.get) if known else None
            return {
                "stance": "abstain", "risk_scores": risk_scores, "riskiest_option_id": riskiest,
                "reasoning": [f"独立风险评估：最高风险选项 {riskiest}"],
                "concerns": [f"{k} 风险值 {v} 偏高" for k, v in sorted(known.items(), key=lambda kv: -kv[1])[:1]],
            }
        if role == "reviewer_user_interest":
            # 代表真实用户利益：不带合成人格，等权看待共有数值维度
            scores, missing = self._equal_weight_scores(options)
            ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
            top_id = ranked[0][0] if ranked else None
            return {
                "stance": "support" if top_id else "abstain",
                "top_option_id": top_id, "scores": scores,
                "reasoning": ["用户利益视角：无合成人格，等权评估共有数值维度"],
                "concerns": missing,
            }
        return {"stance": "abstain", "reasoning": [f"未知角色 {role}"], "concerns": []}

    # ---------- 评分内核 ----------

    def _persona_scores(self, persona: dict, options: list[dict]) -> tuple[dict, list[str]]:
        weights = {k: max(0.0, float(v)) for k, v in (persona.get("dimension_weights") or {}).items()}
        total = sum(weights.values())
        if total <= 0:
            return self._equal_weight_scores(options)
        weights = {k: v / total for k, v in weights.items()}
        # 维度与选项属性求交集（含别名回退）
        dims: dict[str, list[float | None]] = {}
        for dim in weights:
            dims[dim] = [self._attr(option, dim) for option in options]
        if all(all(v is None for v in vals) for vals in dims.values()):
            return self._equal_weight_scores(options)
        missing: list[str] = []
        norm: dict[str, dict[str, float]] = {}
        for dim, values in dims.items():
            direction = _DEFAULT_DIRECTIONS.get(dim, "max")
            known = [float(v) for v in values if v is not None]
            for option, value in zip(options, values):
                if value is None:
                    missing.append(f"{option.get('option_id')}.{dim}")
            if not known:
                continue
            lo, hi = min(known), max(known)
            span = hi - lo
            norm[dim] = {}
            for option, value in zip(options, values):
                oid = option.get("option_id")
                if value is None:
                    norm[dim][oid] = None
                elif span == 0:
                    norm[dim][oid] = 1.0
                else:
                    ratio = (float(value) - lo) / span
                    norm[dim][oid] = ratio if direction == "max" else 1.0 - ratio
        usable = {d: w for d, w in weights.items() if d in norm}
        wtotal = sum(usable.values())
        scores: dict[str, float] = {}
        for option in options:
            oid = option.get("option_id")
            acc, wsum = 0.0, 0.0
            for dim, weight in usable.items():
                value = norm[dim].get(oid)
                if value is None:
                    continue  # 缺失维度不臆造：该维度不计分（缺失≠违规）
                acc += weight * value
                wsum += weight
            scores[oid] = round(acc / wsum, 6) if wsum > 0 else 0.0
        return scores, sorted(set(missing))

    def _equal_weight_scores(self, options: list[dict]) -> tuple[dict, list[str]]:
        if not options:
            return {}, []
        common: set[str] = set()
        for option in options:
            for key, value in (option.get("attributes") or {}).items():
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    common.add(key)
        if not common:
            return {o.get("option_id"): 0.0 for o in options}, []
        norm: dict[str, dict[str, float]] = {}
        for dim in common:
            direction = _DEFAULT_DIRECTIONS.get(dim, "max")
            values = [float(o.get("attributes", {}).get(dim)) for o in options]
            lo, hi = min(values), max(values)
            span = hi - lo
            norm[dim] = {}
            for option, value in zip(options, values):
                oid = option.get("option_id")
                norm[dim][oid] = 1.0 if span == 0 else (
                    (value - lo) / span if direction == "max" else 1.0 - (value - lo) / span
                )
        scores = {}
        for option in options:
            oid = option.get("option_id")
            scores[oid] = round(sum(norm[d][oid] for d in common) / len(common), 6)
        return scores, []

    @staticmethod
    def _attr(option: dict, dimension: str) -> Any:
        attrs = option.get("attributes") or {}
        if dimension in attrs:
            return attrs[dimension]
        for alias in _DIMENSION_ALIASES.get(dimension, ()):
            if alias in attrs:
                return attrs[alias]
        return None

    def _generic(self, request: ModelRequest) -> ModelResponse:
        content = f"（{self.name} 通用 Mock 响应）"
        return ModelResponse(content=content, model=f"{self.name}-1", adapter=self.name,
                             provider="mock-persona", input_tokens=10, output_tokens=5)
