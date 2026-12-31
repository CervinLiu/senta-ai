"""F25.3 换模型重试 + F32.3 只重试该部分。

这两件事容易被混为一谈，实际是两种不同粒度：

* **换模型（F25.3）**：同一个请求，主模型明确拒绝/不可用（401、403、404、限流类
  4xx）时，可以换**另一家**适配器再要一次；但只要出现超时、5xx 或响应体无法解析，
  供应商可能已经执行并计费，**绝不重发**——那是重复付费，不是容错。
* **只重试该部分（F32.3）**：一次决策由多段组成（取数→评审→综合→落库），
  失败时只回退**出错的那一段**，已经成功且已计费的分支不重跑。

本模块只提供判定与计划，不自己发请求：调用方（gateway / 编排层）按判定执行。
"""

from __future__ import annotations

import os
from typing import Any

# 可切换适配器的失败类型：供应商明确拒收，同一请求换一家不会造成重复副作用
_SWITCHABLE_STATUS = {401, 402, 403, 404, 405, 422, 429}


def model_switch_enabled(config: dict | None = None) -> bool:
    """换模型是否启用。默认启用；显式设置 SENTA_ALLOW_MODEL_SWITCH=0 可关闭。

    关闭后行为与 2.0.0 之前完全一致（只用指定适配器，失败即如实上报）。
    """
    flag = os.getenv("SENTA_ALLOW_MODEL_SWITCH")
    if flag is not None:
        return flag.strip() not in ("0", "false", "False", "no")
    models = (config or {}).get("models") or {}
    if "allow_model_switch" in models:
        return bool(models["allow_model_switch"])
    return True


def is_switchable_error(error: Exception | None) -> tuple[bool, str]:
    """能否换一家模型重试；返回 (可否, 原因)。

    宁可少试一次，也不能在结果不确定时重发。
    """
    if error is None:
        return False, "无错误"
    details = getattr(error, "details", {}) or {}
    if details.get("recorded") is False and not details.get("ambiguous"):
        return True, "请求未到达供应商（连接前失败或已知不可用端点跳过）"
    if details.get("ambiguous"):
        return False, "结果不确定（可能已执行并计费），不得重发"
    status = details.get("status_code")
    if isinstance(status, int):
        if status in _SWITCHABLE_STATUS:
            return True, f"供应商以 {status} 明确拒收，换一家不会造成重复副作用"
        if 500 <= status < 600:
            return False, f"供应商 {status}，请求可能已执行，不得自动重发"
        return False, f"供应商返回 {status}，不做自动重发"
    if details.get("recorded") is False:
        return True, "请求未到达供应商（连接前失败）"
    return False, "无法确认请求是否到达供应商，按不重发处理"


def switch_candidates(available: list[str], primary: str, *, tried: list[str] | None = None) -> list[str]:
    """可换的模型清单：排除主模型与已试过的，保持注册顺序（确定性）。"""
    tried = list(tried or [])
    return [name for name in available if name != primary and name not in tried]


def describe_switch(primary: str, used: str | None, reason: str) -> dict:
    """给用户看的换模型说明：换了没有、为什么换、换到谁。"""
    if not used or used == primary:
        return {"switched": False, "primary": primary, "used": primary, "reason": reason}
    return {
        "switched": True, "primary": primary, "used": used, "reason": reason,
        "note": "已改由备用API回答；费用按各家实际调用记录。原API若超时仍可能收费，未知预留不会被伪造为零。",
    }


# ─────────────────────────── F32.3 只重试该部分 ───────────────────────────

# 决策链九段中，哪些段可以独立重试（有幂等输入、不依赖半成品）
RETRYABLE_STAGES: tuple[str, ...] = (
    "understand", "ingest_material", "build_context", "compare",
    "review", "synthesize", "plan", "retrospect",
)


def partial_retry_plan(
    *,
    completed: list[str],
    failed: list[str],
    downstream: dict[str, list[str]] | None = None,
) -> dict:
    """算出重试范围：只重跑失败段及其下游，已完成的段一律跳过。

    ``downstream`` 描述"某段失败后哪些段必须跟着重算"（默认 review→synthesize→plan）。
    """
    default_downstream = {
        "understand": ["build_context", "compare", "review", "synthesize", "plan"],
        "ingest_material": ["build_context", "compare", "review", "synthesize", "plan"],
        "build_context": ["compare", "review", "synthesize", "plan"],
        "compare": ["synthesize", "plan"],
        "review": ["synthesize"],
        "synthesize": ["plan"],
    }
    downstream = downstream or default_downstream
    retry: list[str] = []
    for stage in failed:
        if stage not in retry:
            retry.append(stage)
        for later in downstream.get(stage, []):
            if later not in retry:
                retry.append(later)
    retry = [s for s in retry if s in RETRYABLE_STAGES]
    skipped = [s for s in completed if s not in retry]
    return {
        "retry_stages": retry,
        "skip_stages": skipped,
        "reused_results": len(skipped),
        "note": (
            "只重跑失败段及其下游；已完成且已计费的部分不重复调用，"
            "因此重试不会把已经成功的分支再付一次钱。"
        ) if retry else "没有需要重试的部分。",
        "saves_recompute": bool(skipped) and bool(retry),
    }


def stage_summary(record: dict[str, Any]) -> dict:
    """把任务记录里的 stage 字段翻译成"哪一步、要不要重试"。"""
    stage = str(record.get("stage") or "")
    failed = str(record.get("status") or "") in ("failed", "cancelled")
    return {
        "stage": stage,
        "failed": failed,
        "retryable": failed and stage in RETRYABLE_STAGES,
        "advice": (
            f"只重试「{stage}」这一步即可，前面的结果可以复用"
            if failed and stage in RETRYABLE_STAGES
            else ("整段重来" if failed else "无需重试")
        ),
    }
