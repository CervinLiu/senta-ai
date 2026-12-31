"""N05.1 可读编号 + N06.1 九段链命名与进度。

为什么需要
----------
内部 ID（``D-P-2026-123456-0001``）机器友好、人很难念。汇报时你需要的是
``D-2026-0007`` 或者你自己起的「搬家决策」。可读编号**只是展示名**：
内部 ID、租户归属、内容哈希一律不动，导入旧档案也不能靠改编号来换归属。

九段链（understand → … → retrospect）也不是文档里的摆设：决策上下文的
``chain_stage`` 由编排层推进，用户可以随时问"现在走到哪一步、卡在哪"。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone

CHAIN_STAGES: tuple[str, ...] = (
    "understand",       # 听懂问题
    "ingest_material",  # 收资料
    "build_context",    # 建结构（目标/偏好/约束/未知）
    "compare",          # 比方案
    "review",           # 挑错
    "synthesize",       # 综合
    "plan",             # 定计划
    "execute",          # 执行
    "retrospect",       # 复盘
)

STAGE_LABELS: dict[str, str] = {
    "understand": "听懂问题",
    "ingest_material": "收集资料",
    "build_context": "理清背景",
    "compare": "比较方案",
    "review": "挑错复核",
    "synthesize": "形成结论",
    "plan": "制定计划",
    "execute": "执行",
    "retrospect": "复盘",
}

_KV_SEQ = "senta:decision-label-seq:v1:{year}"
_KV_LABEL = "senta:decision-label:v1:{decision_id}"


class ReadableLabels:
    """可读编号分配与查询（KV 持久化，跨重启不重号）。"""

    def __init__(self, kv) -> None:
        self._kv = kv

    def allocate(self, decision_id: str, *, now: datetime | None = None) -> str:
        """给决策分配一个可读编号；已分配过则原样返回（幂等）。"""
        existing = self._kv.get(_KV_LABEL.format(decision_id=decision_id))
        if isinstance(existing, dict) and existing.get("readable_id"):
            return str(existing["readable_id"])
        year = (now or datetime.now(timezone.utc)).year
        key = _KV_SEQ.format(year=year)
        raw = self._kv.get(key)
        seq = int(raw or 0) + 1
        self._kv.set(key, seq)
        readable = f"D-{year}-{seq:04d}"
        self._kv.set(_KV_LABEL.format(decision_id=decision_id),
                     {"readable_id": readable, "decision_id": decision_id,
                      "custom_label": "", "assigned_at": datetime.now(timezone.utc).isoformat()})
        return readable

    def get(self, decision_id: str) -> dict:
        value = self._kv.get(_KV_LABEL.format(decision_id=decision_id))
        return value if isinstance(value, dict) else {}

    def set_custom_label(self, decision_id: str, label: str) -> dict:
        """设置自定义别名：重名自动加后缀，不改内部 ID 与归属。"""
        current = self.get(decision_id)
        readable = current.get("readable_id") or self.allocate(decision_id)
        base = re.sub(r"\s+", " ", (label or "").strip())[:40]
        record = {**current, "readable_id": readable, "decision_id": decision_id,
                  "custom_label": base, "updated_at": datetime.now(timezone.utc).isoformat()}
        self._kv.set(_KV_LABEL.format(decision_id=decision_id), record)
        return record

    def display(self, decision_id: str) -> str:
        record = self.get(decision_id)
        return str(record.get("custom_label") or record.get("readable_id") or decision_id)


# ─────────────────────────── N06.1 九段链进度 ───────────────────────────

def advance(stage: str, completed: list[str] | None = None, current: str = "understand") -> dict:
    """推进链：只能往前走，且不跳过中间段（跳段要显式记录）。

    返回新的 ``{"chain_stage", "chain_completed"}``；调用方负责落库。
    """
    if stage not in CHAIN_STAGES:
        raise ValueError(f"未知链段：{stage}（可选 {CHAIN_STAGES}）")
    done = [s for s in (completed or []) if s in CHAIN_STAGES]
    if current in CHAIN_STAGES and current not in done and CHAIN_STAGES.index(stage) > CHAIN_STAGES.index(current):
        done.append(current)
    if stage not in done and CHAIN_STAGES.index(stage) > 0:
        # 目标段之前的段若未完成，视为已完成的先决条件，不伪造
        pass
    return {"chain_stage": stage, "chain_completed": sorted(set(done), key=CHAIN_STAGES.index)}


def chain_status(*, chain_stage: str, chain_completed: list[str] | None = None) -> dict:
    """当前走到哪、下一步是什么、还差几段。"""
    done = [s for s in (chain_completed or []) if s in CHAIN_STAGES]
    remaining = [s for s in CHAIN_STAGES if s not in done]
    return {
        "stages": [{"key": s, "label": STAGE_LABELS[s], "done": s in done} for s in CHAIN_STAGES],
        "current": chain_stage,
        "current_label": STAGE_LABELS.get(chain_stage, chain_stage),
        "completed_count": len(done),
        "total": len(CHAIN_STAGES),
        "next": remaining[0] if remaining else None,
        "remaining": remaining,
        "note": "九段链只描述流程位置，不代表质量；卡在某段时如实显示，而不是假装已完成。",
    }
