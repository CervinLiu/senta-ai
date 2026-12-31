"""执行层：ExecutionPlan、PlanTask、Approval、ExecutionReceipt。

执行目标三类：人类 / 模拟执行器 / 外部 Agent（SDA-AGT-002）。
高风险动作必须经过 Approval；receipt 记录回执与补偿能力。
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.domain.base import SdaEntity


class OwnerKind(str, Enum):
    HUMAN = "human"
    MOCK = "mock"              # 内置模拟执行器（比赛/离线演示）
    EXTERNAL_AGENT = "external_agent"
    CONNECTOR = "connector"


class TaskStatus(str, Enum):
    PENDING = "pending"
    BLOCKED = "blocked"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"
    COMPENSATED = "compensated"
    REVOKED = "revoked"  # 用户主动撤销（SDA-AGT-003）：未执行任务的撤回，与 canceled（停止条件触发）区分


# 可撤销状态：尚未终态执行的任务（running 只能走补偿路径）
REVOCABLE_TASK_STATUSES = (
    TaskStatus.PENDING, TaskStatus.BLOCKED,
    TaskStatus.AWAITING_APPROVAL, TaskStatus.APPROVED,
)


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"


class ReceiptStatus(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    COMPENSATED = "compensated"


class PlanTask(SdaEntity):
    task_id: str
    plan_id: str
    title: str
    description: str = ""
    owner_kind: OwnerKind = OwnerKind.HUMAN
    owner_id: str = ""
    depends_on: list[str] = Field(default_factory=list)
    status: TaskStatus = TaskStatus.PENDING
    risk_level: str = "low"  # low | medium | high
    approval_required: bool = False
    input_payload: dict = Field(default_factory=dict)
    stop_condition: str | None = None
    # F28.1：任务必须能回答「什么时候做、要什么、怎样算做完」。
    # 三项都可留空，但留空会被 plan_quality() 如实列为缺口，不假装计划已完整。
    due_at: str | None = None            # ISO8601 或自然语言截止描述
    estimated_minutes: int | None = None
    resources: list[str] = Field(default_factory=list)   # 需要的人/钱/工具/授权
    done_criteria: str = ""              # 完成标准（可验收）
    # 撤销留痕：谁撤的、为什么（撤销不可静默）
    revoke_reason: str | None = None
    revoked_by: str | None = None


class Approval(SdaEntity):
    approval_id: str
    plan_id: str
    task_id: str | None = None
    requested_by: str = "sda"
    reason: str = ""
    status: ApprovalStatus = ApprovalStatus.PENDING
    decided_by: str | None = None
    decided_at: str | None = None
    note: str = ""


class ExecutionReceipt(SdaEntity):
    receipt_id: str
    execution_id: str
    task_id: str
    # 归属计划（租户隔离链上的一环：回执可独立解析到 project，D-080）
    plan_id: str = ""
    status: ReceiptStatus
    output: dict = Field(default_factory=dict)
    error: str | None = None
    started_at: str | None = None
    finished_at: str | None = None
    # 撤销/补偿接口：补偿动作描述，供执行器实现
    compensation: dict | None = None
    idempotency_key: str = ""


class ExecutionPlan(SdaEntity):
    plan_id: str
    decision_id: str
    project_id: str
    title: str
    tasks: list[PlanTask] = Field(default_factory=list)
    stop_conditions: list[str] = Field(default_factory=list)
    status: str = "draft"  # draft | approved | executing | done | aborted
    approvals: list[Approval] = Field(default_factory=list)

    def plan_quality(self) -> dict:
        """F28.1：计划完整度自检——缺时间/资源/完成标准的任务逐一列名。"""
        gaps = [
            {"task_id": t.task_id, "title": t.title,
             "missing": [name for name, ok in (
                 ("due_at", bool(t.due_at)),
                 ("resources", bool(t.resources)),
                 ("done_criteria", bool(t.done_criteria)),
             ) if not ok]}
            for t in self.tasks
        ]
        gaps = [g for g in gaps if g["missing"]]
        return {
            "tasks_total": len(self.tasks),
            "tasks_incomplete": len(gaps),
            "gaps": gaps,
            "complete": not gaps,
            "note": "缺口不阻断执行，但会在计划里如实标出，避免看起来像万事俱备。",
        }


class Retrospect(SdaEntity):
    """执行后复盘（SDA-AGT-003）：预期 vs 实际，教训回写决策记录。

    - expected 快照自 DecisionResult（推荐项/原因/风险），防"事后改写预期"；
    - lessons 与 rating 进 retrospect 文档并可检索，反哺评估集与后续同类决策；
    - 复盘只追加不修改：决策上下文经 retrospect_ids 关联（写回），原结果不动。
    """

    retrospect_id: str
    decision_id: str
    plan_id: str | None = None
    project_id: str
    expected: dict = Field(default_factory=dict)   # {option_id, reasons, risks}
    actual_outcome: str = ""                        # succeeded | partial | failed | abandoned
    actual_result: str = ""
    observations: list[str] = Field(default_factory=list)
    metrics: dict = Field(default_factory=dict)     # 实际指标 vs 预期指标
    lessons: list[str] = Field(default_factory=list)
    rating: int | None = None                       # 1—5，可选
    created_by: str = "user"
    # F28.4：预期 vs 实际的自动比较结果（规则生成，不靠人工对照）。
    # 只描述"差在哪"，不替用户判定成败归因。
    comparison: dict = Field(default_factory=dict)
