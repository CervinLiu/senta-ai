"""F32.4 预算策略：接近/超过预算时说明、降级、等确认，而不是一句"超了"。

硬边界仍然保留（``BudgetExceededError`` 不会被吞掉），这里补的是**到了边界之前
和刚过边界时该说什么、还能做什么**：

* < 80%：正常执行；
* 80%–100%：降级到便宜模式（快速模型/规则解释），并明确告诉用户"因为接近预算"；
* ≥ 100%：不发起新调用，说明已用/上限/可选项，等用户确认后再放开。

它不改变额度本身，也不偷偷放宽 —— 只把"为什么停、还能怎么办"讲清楚。
"""

from __future__ import annotations

from senta.core.errors import BudgetExceededError
from senta.framework.extensions import budget_policy


def _usage(gateway) -> tuple[float, float | None]:
    used = float(getattr(gateway, "_cost_month_cny", 0.0) or 0.0)
    limit = getattr(gateway, "monthly_budget_cny", None)
    return used, (float(limit) if limit is not None else None)


def snapshot(gateway, config: dict | None = None) -> dict:
    """当前预算状态 + 策略建议（不触发调用）。"""
    used, limit = _usage(gateway)
    if limit is None:
        return {
            "available": True, "used_cny": round(used, 4), "limit_cny": None, "ratio": None,
            "action": "proceed", "label": "未设置月度上限，按实际用量计费",
            "note": "没有上限时不假装有策略；建议部署方设置 SENTA_MONTHLY_ALLOWANCE_CNY。",
        }
    policy = budget_policy(used_cny=used, limit_cny=limit)
    return {"available": True, **policy}


def guard(gateway, config: dict | None = None, *, estimated_cny: float = 0.0) -> dict:
    """调用前检查。超限抛错（带可读策略），接近上限返回降级建议。"""
    state = snapshot(gateway, config)
    limit = state.get("limit_cny")
    if limit is None:
        return state
    projected = float(state["used_cny"]) + max(0.0, float(estimated_cny))
    if projected >= limit:
        raise BudgetExceededError(
            f"本月费用已达上限：已用 {state['used_cny']:.2f} / 上限 {limit:.2f} 元。"
            "没有启动新的模型调用；可调高上限或等下月重置后重试。",
            details={
                "used_cny": state["used_cny"], "limit_cny": limit,
                "action": "wait_for_confirmation",
                "options": ["调高 SENTA_MONTHLY_ALLOWANCE_CNY", "只使用规则结果（不调模型）", "下月重置后重试"],
            },
        )
    return state


def degrade_notice(state: dict, *, mode: str) -> dict | None:
    """接近预算时给出降级说明；不接近则返回 None。"""
    if state.get("action") != "degrade_with_notice":
        return None
    return {
        "degraded": True,
        "from": mode,
        "to": "quick",
        "reason": state.get("label") or "接近本月预算上限",
        "used_cny": state.get("used_cny"),
        "limit_cny": state.get("limit_cny"),
        "note": "已改用更省的方式回答：仍然基于规则结果，但少花一次模型调用。",
    }
