"""F28.4 预期 vs 实际：复盘时自动比较，而不是让用户凭记忆对照。

过去复盘要用户自己回忆"当初说会怎样、后来实际怎样"。这里把两边都变成
可比对的字段，缺哪边就说哪边缺，**不替用户判断成败、也不编造归因**。

比较维度：
* 推荐方案 vs 实际采用方案（选了别的，就是一次偏离，值得记录原因）
* 预期风险 vs 实际出现的问题
* 预期数值指标 vs 实际填写的指标（只比双方都有的键）
"""

from __future__ import annotations

from senta.domain.context import DecisionContext
from senta.domain.decision_result import DecisionResult


def _num(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        text = str(value).strip().replace("%", "")
        return float(text) if text else None
    except (TypeError, ValueError):
        return None


def compare(
    *,
    result: DecisionResult | None,
    context: DecisionContext,
    actual_outcome: str,
    actual_result: str,
    metrics: dict | None,
    observations: list[str] | None = None,
) -> dict:
    """生成结构化对账结果，供复盘文档与前端展示。"""
    metrics = dict(metrics or {})
    expected_option = result.recommended_option_id if result else None
    actual_option = str(metrics.pop("option_id", "") or "").strip()
    names = {o.option_id: o.name for o in context.options}

    deviations: list[dict] = []
    if expected_option and actual_option and actual_option != expected_option:
        deviations.append({
            "kind": "option_deviation",
            "expected": {"option_id": expected_option, "name": names.get(expected_option, expected_option)},
            "actual": {"option_id": actual_option, "name": names.get(actual_option, actual_option)},
            "note": "实际选择与当初推荐不同；这不等于当初错了，但值得记下改选原因。",
        })

    expected_risks = list(result.risks) if result else []
    realised = [str(x) for x in (observations or []) if str(x).strip()]
    matched_risks = [
        risk for risk in expected_risks
        if any(token and token in " ".join(realised) for token in [risk[:8]])
    ]

    comparable = {}
    for key, actual_value in metrics.items():
        actual_num = _num(actual_value)
        if actual_num is None:
            comparable[key] = {"actual": actual_value, "expected": None, "comparable": False}
            continue
        expected_num = None
        if result is not None:
            for row in result.score_rows:
                if row.option_id == expected_option:
                    raw = None
                    # 预期值优先取方案的数值属性（同名字段）
                    option = next((o for o in context.options if o.option_id == expected_option), None)
                    if option is not None:
                        raw = option.attributes.get(key)
                    expected_num = _num(raw)
                    break
        entry: dict = {"actual": actual_num, "expected": expected_num,
                       "comparable": expected_num is not None}
        if expected_num is not None:
            entry["delta"] = round(actual_num - expected_num, 6)
            entry["delta_ratio"] = round((actual_num - expected_num) / expected_num, 4) if expected_num else None
        comparable[key] = entry

    gaps: list[str] = []
    if result is None:
        gaps.append("没有找到当时的决策结果，预期一侧为空——这次复盘只能记录实际，无法对比。")
    if not actual_option:
        gaps.append("没有记录实际采用了哪个方案，无法判断是否偏离推荐。")
    if not metrics:
        gaps.append("没有填写任何实际指标，无法比较数值差异。")
    if result is not None and not expected_risks:
        gaps.append("当初没有记录风险项，无法核对风险是否发生。")

    return {
        "expected_option": expected_option,
        "expected_option_name": names.get(expected_option, expected_option) if expected_option else None,
        "actual_option": actual_option or None,
        "actual_option_name": names.get(actual_option, actual_option) if actual_option else None,
        "outcome": actual_outcome or "未填写",
        "outcome_recorded": bool(actual_outcome),
        "deviations": deviations,
        "risk_check": {
            "expected": expected_risks,
            "appeared": matched_risks,
            "appeared_count": len(matched_risks),
            "note": "按字面命中匹配，命中不代表因果；未命中也不代表风险不存在。",
        },
        "metrics": comparable,
        "gaps": gaps,
        "complete_enough": not gaps,
        "not_a_judgement": True,
        "note": "对账只呈现差异，不判定成败、不推断因果；归因留给你自己写。",
    }
