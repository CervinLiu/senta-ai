"""决策链编排（SDA-DEC-002）：

问题→目标→偏好→证据→约束→候选方案→过滤→评分→冲突→第三方案→推演→多次自决→综合。
本模块只做程序确定性部分；理解/解释/语言由 conversation 与 models 层负责。
"""

from __future__ import annotations

from senta.core.hashing import stable_hash
from senta.decision.constraints import evaluate_hard_constraints, verification_by_option
from senta.decision.rationale import option_rationales, stability, unknown_flips
from senta.decision.review import review_third_option, stages_for_revision
from senta.decision.rollout import rollout_stages
from senta.decision.scenarios import compare_with_baseline, run_scenario
from senta.decision.self_decide import run_self_decide, synthesize
from senta.decision.scoring import has_comparable_numeric_evidence, recommendation_allowed, score_options
from senta.decision.third_option import build_third_option
from senta.domain.context import Constraint, DecisionContext
from senta.domain.decision_result import (
    BranchStrategy,
    DecisionBranch,
    DecisionResult,
    Scenario,
    ScoreRow,
)

ENGINE_VERSION = "1.0.0"


def _kind_of(third) -> str:
    """取第三方案的类型码。枚举与纯字符串两种存法都要能读出来。"""
    if third is None:
        return ""
    kind = getattr(third, "kind", "")
    return str(getattr(kind, "value", kind) or "")


class DecisionEngine:
    """纯规则决策引擎：无模型、无网络依赖，可复现。"""

    def __init__(self, hard_constraint_action: str = "eliminate") -> None:
        self.hard_action = hard_constraint_action

    # ---- 链节点 ----

    def filter(self, context: DecisionContext) -> tuple[list[ScoreRow], list[dict]]:
        survivors, violations = evaluate_hard_constraints(
            context.options, context.constraints, action=self.hard_action
        )
        rows, _ = score_options(survivors, context.preferences, context.constraints)
        eliminated_ids = {v["option_id"] for v in violations if v.get("action") == "eliminated"}
        for option in context.options:
            if option.option_id in eliminated_ids and not any(r.option_id == option.option_id for r in rows):
                reason = next((v for v in violations if v["option_id"] == option.option_id), {})
                rows.append(
                    ScoreRow(
                        option_id=option.option_id,
                        option_name=option.name,
                        total_score=0.0,
                        dimension_scores={},
                        eliminated=True,
                        elimination_reason="；".join(x.get("reason", "") for x in reason.get("violations", []))
                        or "硬约束不满足",
                    )
                )
        rows.sort(key=lambda r: (r.eliminated, -r.total_score))
        return rows, violations

    def evaluate(
        self,
        context: DecisionContext,
        *,
        branches: list[DecisionBranch] | None = None,
        scenario_recommendations: list[str | None] | None = None,
        readable_id: str = "",
        revise: bool = True,
    ) -> DecisionResult:
        rows, violations = self.filter(context)
        alive = [r for r in rows if not r.eliminated]
        # 正式推荐只能从"硬限制全部机检通过"的候选里选：缺属性、类型不兼容、
        # 没有机检规则的方案都只能出现在待确认清单，不能被说成"已可行"。
        status = verification_by_option(context.options, context.constraints)
        verified = [r for r in rows if not r.eliminated and status.get(r.option_id) == "ok"]
        # 排名可作为"待确认的暂定排序"，但正式推荐必须有至少一个可验证的
        # 数值比较维度，且不存在阻断性未知。不能因所有分数都是 0 而按 ID
        # 顺序伪造一个确定答案。
        tentative = alive[0].option_id if alive else None
        has_comparable_evidence = has_comparable_numeric_evidence(rows)
        blocking_unknowns = [unknown for unknown in context.unknowns if unknown.blocking]
        recommended = (
            verified[0].option_id
            if verified
            and has_comparable_numeric_evidence(verified)
            and recommendation_allowed(verified, context.unknowns)
            else None
        )

        # 冲突：证据冲突 + 资料缺失
        risks: list[str] = []
        for violation in violations:
            if violation.get("action") == "flagged":
                risks.append(
                    f"{violation['option_name']} 未通过硬约束机检但被保留待确认："
                    + "；".join(v["reason"] for v in violation["violations"])
                )
        for row in rows:
            missing = [d for d, s in row.dimension_scores.items() if s < 0]
            if missing and not row.eliminated:
                risks.append(f"{row.option_name} 缺少维度数据：{missing}（相关评分按剩余权重归一）")

        third = build_third_option(context, rows)

        unknown_ids = [u.unknown_id for u in context.unknowns]
        # Fact ID 只是上下文内部条目，决策结果必须引用可溯源的证据/会话来源 ID。
        evidence_refs = sorted({
            source_id
            for fact in context.facts
            if getattr(fact.kind, "value", fact.kind) == "fact"
            for source_id in fact.source_ids if source_id
        })
        pending = []
        if blocking_unknowns:
            pending.append("存在阻断性未知信息；仅保留暂定排序，不能给出最终推荐")
        if alive and not has_comparable_evidence:
            pending.append("缺少可比较的数值属性；仅保留候选清单，不能给出最终推荐")
        if any(v.get("action") == "flagged" for v in violations):
            pending.append("有方案仅被标记未淘汰，需用户确认")
        if context.constraints and not verified:
            pending.append(
                "没有候选完成硬限制机检（缺属性、规则无效或未提供机检规则），"
                "只保留暂定排序，暂不给出正式推荐"
            )

        reasons = self._reasons(context, rows, recommended, verified)
        # F14.2 每个备选单独说理由 / F15.3 未知可能翻转 / F23.3 稳定性 / F17.2 选后推演
        rationales = option_rationales(context, rows, recommended)
        flips = unknown_flips(context, rows, recommended)
        stability_info = stability(rows, recommended, branches=branches,
                                   scenario_recommendations=scenario_recommendations)
        rollout_info = rollout_stages(context, rows, recommended)
        # F24.1 第三方案遗漏审查 + F24.3 回环修正
        # 回环只修正**系统自己生成**的第三方案，且每次修正都写进 revisions；
        # 用户的方案、推荐结论、评分一律不动。原本没有第三方案 → 补一个；
        # 已有但与处境不匹配（比如有阻断未知却给了组合）→ 换成匹配的那一类，
        # 原方案记在 replaced 里，不静默丢弃。
        review_info = review_third_option(context, rows, third)
        revisions: list[dict] = []
        if revise and review_info.get("needs_revision"):
            target = str(review_info["revision_target"])
            current_kind = _kind_of(third)
            if third is None or current_kind != target:
                supplement = build_third_option(context, rows, target)
                if supplement is not None:
                    revision = {
                        "revision": 1,
                        "trigger": "third_option_review_gap",
                        "target_stage": stages_for_revision(target),
                        "found": target,
                        "action": "补出遗漏的第三方案并重算" if third is None else "换掉不匹配的第三方案",
                        "third_option_kind": str(getattr(supplement.kind, "value", supplement.kind)),
                        "reason": review_info["summary"],
                    }
                    if third is not None:
                        revision["replaced"] = {
                            "name": third.name,
                            "kind": current_kind,
                            "why_replaced": "该第三方案与当前处境不匹配，保留记录以便对照",
                        }
                    revisions.append(revision)
                    third = supplement
                    review_info["revision_applied"] = True
        if third is not None:
            risks.append(f"第三方案「{third.name}」为备选，不直接参与主排序。")

        result = DecisionResult(
            # hash 会在构造后计算，再写入 version + hash 的不可变业务 ID。
            result_id="",
            decision_id=context.decision_id,
            project_id=context.project_id,
            score_rows=rows,
            recommended_option_id=recommended,
            reasons=reasons,
            evidence_refs=evidence_refs,
            risks=risks,
            unknown_ids=unknown_ids,
            third_option=third,
            pending_confirmations=pending,
            # 暂定排序仅供解释资料不足状态，不能替代 recommended_option_id。
            baseline_recommended_option_id=tentative,
            engine_version=ENGINE_VERSION,
            option_rationales=rationales,
            unknown_flips=flips,
            stability=stability_info,
            review=review_info,
            revisions=revisions,
            rollout=rollout_info,
            readable_id=readable_id or context.readable_id,
        )
        result.reproducible_hash = self.reproducible_hash(context, result)
        result.result_id = f"{context.decision_id}-v{context.version}-{result.reproducible_hash[:16]}"
        return result

    def _reasons(self, context: DecisionContext, rows: list[ScoreRow], recommended: str | None,
                 verified: list[ScoreRow] | None = None) -> list[str]:
        if not recommended:
            if not any(not row.eliminated for row in rows):
                return ["无可行方案：所有候选均被硬约束淘汰。"]
            if context.constraints and not verified:
                return [
                    "没有候选完成硬限制机检：缺属性、机检规则无效或硬限制未提供可执行规则。"
                    "暂不输出正式推荐，需补齐属性与规则后重新比较。"
                ]
            if any(unknown.blocking for unknown in context.unknowns):
                return ["存在阻断性未知信息：暂不输出最终推荐，需先补齐资料。"]
            return ["缺少可比较的数值依据：暂不输出最终推荐，需补充属性或偏好。"]
        top = next(r for r in rows if r.option_id == recommended)
        reasons = [f"{top.option_name} 综合得分最高（{top.total_score}）。"]
        dims = {d: s for d, s in top.dimension_scores.items() if s >= 0}
        if dims:
            best = sorted(dims.items(), key=lambda kv: kv[1], reverse=True)[:3]
            reasons.append(
                "优势维度：" + "、".join(f"{d}({round(s, 3)})" for d, s in best) + "。"
            )
        runner_up = next(
            (r for r in rows if not r.eliminated and r.option_id != recommended), None
        )
        if runner_up is not None and abs(top.total_score - runner_up.total_score) < 1e-9:
            reasons.append(
                f"与 {runner_up.option_name} 总分并列（{top.total_score}），"
                "已按最高权重维度原始值确定性决胜（结果可复现）。"
            )
        weights = {p.dimension: p.weight for p in context.preferences}
        if weights:
            reasons.append(f"依据权重：{weights}；约束与属性见决策上下文版本 v{context.version}。")
        return reasons

    def reproducible_hash(self, context: DecisionContext, result: DecisionResult) -> str:
        return stable_hash(
            {
                "engine_version": ENGINE_VERSION,
                "context_hash": context.content_hash(),
                "score_rows": [r.model_dump(mode="json") for r in result.score_rows],
                "recommended": result.recommended_option_id,
                "tentative": result.baseline_recommended_option_id,
                "pending_confirmations": result.pending_confirmations,
            }
        )

    # ---- 组合步骤 ----

    def simulate(
        self,
        context: DecisionContext,
        name: str,
        changes: dict,
        scenario_id: str | None = None,
    ) -> tuple[Scenario, bool, str]:
        scenario_id = scenario_id or f"{context.decision_id}-S1"
        scenario = run_scenario(context, scenario_id, name, changes, hard_action=self.hard_action)
        baseline = run_scenario(
            context, f"{scenario_id}-baseline", "基线（无变化）", {}, hard_action=self.hard_action
        )
        changed, explanation = compare_with_baseline(baseline, scenario)
        scenario.changed = changed
        scenario.delta_explanation = explanation
        return scenario, changed, explanation

    def self_decide(
        self,
        context: DecisionContext,
        strategies: list[BranchStrategy] | None = None,
    ) -> tuple[list[DecisionBranch], str | None, list[str], list[str]]:
        branches = run_self_decide(context, strategies, hard_action=self.hard_action)
        recommended, reasons, divergences = synthesize(branches)
        return branches, recommended, reasons, divergences
