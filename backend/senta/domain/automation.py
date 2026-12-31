"""自动化：触发器与运行记录。触发器只启动评估或通知；高风险经 Approval。"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.domain.base import SdaEntity


class TriggerKind(str, Enum):
    SCHEDULE = "schedule"          # cron / interval
    CONDITION = "condition"        # 指标/状态条件
    FILE_CHANGE = "file_change"    # 文件变化
    TASK_FAILURE = "task_failure"  # 任务失败
    NEW_INFORMATION = "new_information"  # 新信息/新证据
    RESOURCE_CHANGE = "resource_change"  # 预算/时间/资源变化


class AutomationStatus(str, Enum):
    ACTIVE = "active"
    PAUSED = "paused"
    DONE = "done"


class Automation(SdaEntity):
    automation_id: str
    project_id: str
    name: str
    trigger: dict  # {"kind": ..., "spec": {...}}
    # 动作：re-evaluate decision / notify / enqueue approval
    action: dict
    status: AutomationStatus = AutomationStatus.ACTIVE
    last_run_at: str | None = None
    run_count: int = 0


class AutomationRun(SdaEntity):
    run_id: str
    automation_id: str
    project_id: str
    trigger_snapshot: dict = Field(default_factory=dict)
    outcome: str = ""  # evaluated | notified | approval_requested | skipped | failed
    detail: dict = Field(default_factory=dict)
