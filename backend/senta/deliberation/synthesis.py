"""程序化综合：共识/分歧/少数意见/共同盲点/条件敏感性（SDA-DEL-004）。

原则：
- 综合是**程序化统计**，不是再问一次模型——可复现、可审计；
- 硬约束淘汰优先于多数投票（冲突记入 ConflictSet，绝不以投票覆盖约束）；
- 缺失数据只标记，不当违规；
- 少数意见全部保留，suppressed_count 恒为 0。
"""

from __future__ import annotations

from senta.decision.constraints import evaluate_hard_constraints, verification_by_option
from senta.decision.scoring import score_options
from senta.domain.context import DecisionContext


def _top_option(response: dict) -> str | None:
    parsed = response.get("parsed") or {}
    return parsed.get("top_option_id")


def synthesize_consensus(
    *,
    deliberation_id: str,
    decision_id: str,
    context_snapshot: dict,
    responses: list[dict],
    perspectives: dict[str, dict],
) -> dict:
    """输入全部轮次响应，输出综合结果。

    返回 {"consensus": {...}, "dissent": {...}, "conflicts": [...]}（均为 dict）。
    responses: PerspectiveResponse.to_dict() 列表；perspectives: perspective_id -> 档案 dict。
    """
    context = DecisionContext.model_validate(context_snapshot)
    options = context.options

    succeeded = [r for r in responses if r.get("status") == "succeeded"]
    r1 = [r for r in succeeded if r.get("round_number") == 1 and r.get("role") == "perspective"]
    r2 = [r for r in succeeded if r.get("round_number") == 2 and r.get("role") == "perspective"]
    r3 = [r for r in succeeded if r.get("round_number") == 3]

    # ---- 投票：优先采用互审后（第二轮）结论 ----
    vote_source = r2 if r2 else r1
    valid_ids = {option.option_id for option in options}
    vote_counts: dict[str, int] = {}
    voters: dict[str, list[dict]] = {}
    invalid_votes: dict[str, int] = {}
    for response in vote_source:
        option_id = _top_option(response)
        if not option_id:
            continue
        if option_id not in valid_ids:
            # 模型说了一个不存在的方案：记录为冲突，绝不参与推荐
            invalid_votes[option_id] = invalid_votes.get(option_id, 0) + 1
            continue
        vote_counts[option_id] = vote_counts.get(option_id, 0) + 1
        voters.setdefault(option_id, []).append(response)
    total_votes = sum(vote_counts.values())

    # ---- 硬约束（规则引擎，优先于投票） ----
    survivors, violations = evaluate_hard_constraints(options, context.constraints, action="eliminate")
    eliminated = {v["option_id"] for v in violations if v.get("action") == "eliminated"}
    flagged = [v for v in violations if v.get("action") == "flagged"]
    status = verification_by_option(options, context.constraints)
    verified = {option_id for option_id, state in status.items() if state == "ok"}
    blocking_unknowns = [u for u in context.unknowns if u.blocking]

    # ---- 规则引擎兜底评分（全失败/无投票时使用；也用于投票并列时确定性决胜） ----
    rows, used_weights = score_options(options, context.preferences, context.constraints)
    rule_rank = [row.option_id for row in rows]
    # 正式综合只能落在"未被淘汰且硬限制已机检通过"的候选上
    candidates = [oid for oid in rule_rank if oid not in eliminated and oid in verified]

    # ---- 推荐方案 ----
    recommended: str | None = None
    conflicts: list[dict] = []
    hard_constraint_conflicts: list[str] = []
    if invalid_votes:
        conflicts.append({
            "conflict_id": f"CF-{deliberation_id}-invalid-option",
            "deliberation_id": deliberation_id,
            "kind": "vote_vs_invalid_option",
            "members": sorted(invalid_votes),
            "description": "模型投票给了上下文中不存在的方案：" + "；".join(
                f"{oid}（{count} 票）" for oid, count in sorted(invalid_votes.items())
            ),
            "resolution": "非法方案票数不计入统计，也不得成为推荐",
            "resolved_by": "rule:engine",
        })
    if blocking_unknowns:
        conflicts.append({
            "conflict_id": f"CF-{deliberation_id}-blocking-unknown",
            "deliberation_id": deliberation_id,
            "kind": "blocking_unknown",
            "members": [u.unknown_id for u in blocking_unknowns],
            "description": "存在阻断性未知信息，主判断暂不推荐；综合层不得另选方案",
            "resolution": "与主判断一致：暂不给出推荐，只保留分歧与候选清单",
            "resolved_by": "rule:engine",
        })
    if blocking_unknowns:
        recommended = None
    elif total_votes == 0:
        # 全部模型失败/超时 → 规则引擎安全降级
        recommended = candidates[0] if candidates else None
    else:
        ranked_votes = sorted(
            vote_counts.items(),
            key=lambda kv: (-kv[1], rule_rank.index(kv[0]) if kv[0] in rule_rank else 10**6, kv[0]),
        )
        recommended = ranked_votes[0][0]
        if recommended not in candidates:
            # 多数投票与硬约束/机检状态冲突：约束优先，不得以投票覆盖
            conflict_id = f"CF-{deliberation_id}-vote-vs-constraint"
            hard_constraint_conflicts.append(recommended)
            conflicts.append({
                "conflict_id": conflict_id, "deliberation_id": deliberation_id, "kind": "vote_vs_constraint",
                "members": [recommended],
                "description": (
                    f"多数投票选择 {recommended}，但其违反硬约束或未完成硬限制机检，"
                    "不能作为正式推荐"
                ),
                "resolution": "硬约束优先：改推荐候选中得票最高者；没有合格候选则不推荐",
                "resolved_by": "rule:engine",
            })
            recommended = candidates[0] if candidates else None
        if len(ranked_votes) > 1 and ranked_votes[0][1] == ranked_votes[1][1]:
            conflicts.append({
                "conflict_id": f"CF-{deliberation_id}-score-tie", "deliberation_id": deliberation_id, "kind": "score_tie",
                "members": [ranked_votes[0][0], ranked_votes[1][0]],
                "description": f"{ranked_votes[0][0]} 与 {ranked_votes[1][0]} 得票相同",
                "resolution": "按规则引擎评分顺序（含确定性 tie-break）决胜，结果可复现",
                "resolved_by": "rule:engine",
            })

    # ---- 分歧与少数意见（全部保留） ----
    minority: list[dict] = []
    for response in vote_source:
        option_id = _top_option(response)
        if option_id and option_id != recommended:
            minority.append({
                "perspective_id": response.get("perspective_id"),
                "option_id": option_id,
                "reasoning": (response.get("parsed") or {}).get("reasoning", []),
                "round": response.get("round_number"),
                "model_ref": response.get("model_ref", ""),
            })
    # F21.2：少数意见补上"什么情况下它才更合适"，让它在条件变化时可被回查
    from senta.decision.rationale import minority_applicability

    minority = minority_applicability(context, rows, minority) or minority

    # F20.3：改判原因——第一轮到第二轮换了首选时，记录为什么换，没说明就写"未说明"
    change_reasons: list[dict] = []
    first_by_perspective = {
        r.get("perspective_id"): _top_option(r) for r in r1 if r.get("perspective_id")
    }
    for response in r2:
        perspective_id = response.get("perspective_id")
        before = first_by_perspective.get(perspective_id)
        after = _top_option(response)
        if before and after and before != after:
            parsed = response.get("parsed") or {}
            change_reasons.append({
                "perspective_id": perspective_id,
                "from_option_id": before,
                "to_option_id": after,
                "reason": str(parsed.get("change_reason") or "").strip() or "模型未说明改判原因",
                "reason_recorded": bool(str(parsed.get("change_reason") or "").strip()),
                "round": response.get("round_number"),
            })
    disagreements = [f"{oid} 获 {votes} 票" for oid, votes in
                     sorted(vote_counts.items(), key=lambda kv: (-kv[1], kv[0]))]

    # ---- 偏好冲突 ----
    if len(vote_counts) > 1:
        conflicts.append({
            "conflict_id": f"CF-{deliberation_id}-preference", "deliberation_id": deliberation_id, "kind": "preference_conflict",
            "members": sorted(vote_counts),
            "description": "视角间首选不同：" + "；".join(disagreements),
            "resolution": "保留分歧并计入少数意见报告，不由综合层静默统一",
            "resolved_by": "rule:engine",
        })

    # ---- 事实争议 ----
    fact_reviews = [r for r in r3 if r.get("role") == "reviewer_facts"]
    unverified: list[str] = []
    for review in fact_reviews:
        unverified.extend((review.get("parsed") or {}).get("unverified", []))
    if unverified:
        conflicts.append({
            "conflict_id": f"CF-{deliberation_id}-facts", "deliberation_id": deliberation_id, "kind": "fact_dispute",
            "members": unverified[:20],
            "description": f"{len(unverified)} 项属性陈述未获事实支持（缺失≠违规，仅标记待确认）",
            "resolution": "列入待确认清单，不据此淘汰任何方案",
            "resolved_by": "rule:engine",
        })

    # ---- 共同盲点：所有视角与偏好均未评估的属性 ----
    covered_dims = {str(p.dimension) for p in context.preferences}
    for profile in perspectives.values():
        covered_dims.update((profile.get("dimension_weights") or {}).keys())
    blindspots: list[str] = []
    for option in options:
        for key in option.attributes:
            if key not in covered_dims:
                blindspots.append(f"{option.option_id}.{key}")
    blindspots = sorted(set(blindspots))
    if context.unknowns:
        blindspots.extend(f"未知项: {u.question}" for u in context.unknowns)

    # ---- 条件敏感性：单一维度权重置 1 时冠军是否翻转 ----
    # 只对真正参与过评分的维度做敏感性分析（偏好维度 + 选项共有数值属性），
    # 避免把无法评分的维度算成"假翻转"。
    numeric_dims: set[str] = set()
    for option in options:
        for key, value in option.attributes.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                numeric_dims.add(key)
    sensitivities: list[dict] = []
    for dimension in sorted(set(used_weights) | numeric_dims):
        solo_rows, _ = score_options(options, context.preferences, context.constraints,
                                     weights_override={dimension: 1.0})
        if not solo_rows:
            continue
        winner = solo_rows[0].option_id
        if winner != recommended and winner not in eliminated and winner in verified:
            sensitivities.append({
                "condition": f"若以 {dimension} 为唯一标准",
                "flips_to": winner,
                "note": "当前推荐结论对该条件敏感，需向用户明示",
            })

    # ---- 缺失数据标记 ----
    missing_flags = [
        {"option_id": v["option_id"], "reason": "硬约束资料缺失，待确认（缺失≠违规）",
         "detail": v["violations"]}
        for v in flagged
    ]
    constraint_reviews = [r for r in r3 if r.get("role") == "reviewer_constraints"]
    for review in constraint_reviews:
        for option_id, verdict in ((review.get("parsed") or {}).get("option_results") or {}).items():
            if verdict == "missing_data":
                missing_flags.append({"option_id": option_id, "reason": "约束审查发现资料缺失，待确认",
                                      "detail": []})

    consensus_level = round(vote_counts.get(recommended, 0) / total_votes, 6) if total_votes else 0.0
    statistics = {
        "responses_total": len(responses),
        "responses_succeeded": len(succeeded),
        "responses_failed": len([r for r in responses if r.get("status") == "failed"]),
        "responses_timeout": len([r for r in responses if r.get("status") == "timeout"]),
        "responses_canceled": len([r for r in responses if r.get("status") == "canceled"]),
        "perspectives_voted": len(vote_source),
        "vote_source_round": vote_source[0].get("round_number") if vote_source else None,
        "adapters_used": sorted({r.get("adapter", "") for r in succeeded if r.get("adapter")}),
        "total_latency_ms": sum(r.get("latency_ms", 0) for r in succeeded),
    }
    consensus = {
        "consensus_id": f"CON-{deliberation_id}",
        "deliberation_id": deliberation_id,
        "decision_id": decision_id,
        "consensus_level": consensus_level,
        "vote_counts": vote_counts,
        "agreements": [f"推荐 {recommended}（{vote_counts.get(recommended, 0)}/{total_votes} 票）"] if recommended else [],
        "disagreements": disagreements,
        "minority_opinions": minority,
        "common_blindspots": blindspots,
        "conditional_sensitivities": sensitivities,
        "change_reasons": change_reasons,
        "hard_constraint_conflicts": hard_constraint_conflicts,
        "eliminated_by_constraints": sorted(eliminated),
        "missing_data_flags": missing_flags,
        "recommended_option_id": recommended,
        "degraded": total_votes == 0,
        "statistics": statistics,
    }
    dissent = {
        "dissent_id": f"DIS-{deliberation_id}",
        "deliberation_id": deliberation_id,
        "minority_opinions": minority,
        "preserved": True,
        "suppressed_count": 0,
        "notes": "少数意见全文保留，未经任何静默删除或改写",
    }
    return {"consensus": consensus, "dissent": dissent, "conflicts": conflicts}
