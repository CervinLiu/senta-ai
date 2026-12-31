"""隔离体系领域实体（1.0.17，SDA-ISO-001/002/003）。

三层隔离的持久化形态：
- 用户/租户隔离：TaskExecution 携带 tenant_id + user_id 双归属；
- 任务/会话隔离：task_id / execution_id / session_id 一对一生效；
- 投影与工作区：ContextSnapshot 只读副本、ProposedProfileUpdate 待确认提案、
  TaskWorkspace 独立目录与配额。

投影与提案的写入路径只有一条：ProjectionService；任务侧只能读快照、提提案。
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.domain.base import SdaEntity


class TaskExecutionStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELED = "canceled"


# 合法状态迁移（显式白名单，不靠字符串拼凑）
TASK_TRANSITIONS: dict[TaskExecutionStatus, tuple[TaskExecutionStatus, ...]] = {
    TaskExecutionStatus.PENDING: (TaskExecutionStatus.RUNNING, TaskExecutionStatus.CANCELED),
    TaskExecutionStatus.RUNNING: (
        TaskExecutionStatus.SUCCEEDED,
        TaskExecutionStatus.FAILED,
        TaskExecutionStatus.CANCELED,
    ),
    TaskExecutionStatus.SUCCEEDED: (),
    TaskExecutionStatus.FAILED: (),
    TaskExecutionStatus.CANCELED: (),
}


class SnapshotKind(str, Enum):
    USER_GRAPH = "user_graph"          # 用户画像受控只读投影
    CORE_CONTEXT = "core_context"      # 项目核心上下文受控只读投影


class ProposalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"      # 用户已批准，尚未落库
    REJECTED = "rejected"
    APPLIED = "applied"        # 已由用户侧路径落库为正式画像条目
    WITHDRAWN = "withdrawn"    # 任务自行撤回


class TaskExecution(SdaEntity):
    """一次 Agent 执行的隔离运行时记录。

    task_id / execution_id / workspace_id / context_snapshot_id 四 ID 一对一生效；
    tenant_id + user_id 双归属是跨用户/跨租户双重拒绝的判定依据。
    """

    task_id: str
    execution_id: str
    session_id: str = ""
    project_id: str = ""
    tenant_id: str
    user_id: str
    identity_id: str = ""               # 调用主体归因（与数据归属 user_id 分离）
    workspace_id: str = ""
    context_snapshot_id: str = ""       # 本任务的基础上下文快照
    user_graph_snapshot_id: str = ""    # 用户图谱投影（只读副本）
    core_context_snapshot_id: str = ""  # 核心上下文投影（只读副本）
    intent: str = ""
    status: TaskExecutionStatus = TaskExecutionStatus.PENDING
    # 分级结果由 TaskClassifier（1.0.17 批次 B）回填；此处只存事实不存判断
    classification: str = ""
    classification_reasons: list[str] = Field(default_factory=list)
    result: dict = Field(default_factory=dict)
    error: str = ""
    cancel_reason: str = ""
    trace_id: str = ""


class TaskWorkspace(SdaEntity):
    """任务独立工作区：目录 + 配额快照（创建时冻结，运行中不放宽）。"""

    workspace_id: str
    task_id: str
    tenant_id: str
    user_id: str
    relative_path: str                  # workspace/{tenant}/{user}/{task}
    quotas: dict = Field(default_factory=dict)


class ContextSnapshot(SdaEntity):
    """受控只读投影：任务可读，任务不能直接改原始图谱/原始版本。

    content 为深拷贝副本；读取路径再深拷贝一次返回，
    调用方持有引用也无法回写存储中的副本。
    """

    snapshot_id: str
    task_id: str
    kind: SnapshotKind
    tenant_id: str
    user_id: str
    project_id: str = ""
    source_ids: list[str] = Field(default_factory=list)
    content: dict = Field(default_factory=dict)
    content_digest: str = ""


class ProposedProfileUpdate(SdaEntity):
    """任务侧对用户画像的变更提案：只能提出，必须经用户确认后才可能生效。

    任务永不直接写 user_profile_item；apply 路径由用户侧显式触发，
    且仅 pending→approved→applied 一条合法链。
    """

    proposal_id: str
    task_id: str = ""
    user_id: str
    project_id: str = ""
    tenant_id: str = ""
    target_item_id: str = ""            # 更新既有条目时指向；新增时为空
    kind: str = ""                      # ProfileItemKind
    statement: str = ""
    reason: str = ""
    status: ProposalStatus = ProposalStatus.PENDING
    decided_by: str = ""
    decided_note: str = ""
    trace_id: str = ""
