"""任务运行时（1.0.17，SDA-ISO-002）：每次 Agent 执行四 ID 一对一生效。

    task_id / execution_id / workspace_id / context_snapshot_id

任务默认只能：
    读允许共享的用户画像摘要 / 项目核心上下文 / 当前项目被授权证据 /
    读写自己的临时状态；
任务默认不能：
    读其他任务私有上下文 / 改用户原始画像 / 覆盖项目原始核心上下文 /
    读其他用户数据 / 调用未授权工具 / 读其他任务临时文件。

所有读写先过 UserGuard（存储层）+ ensure_user_access（服务层）双重闸。
"""

from __future__ import annotations

import secrets
from pathlib import Path

from senta.core.errors import ConflictError, NotFoundError, ValidationError
from senta.core.ids import new_execution_id
from senta.domain.isolation import (
    TASK_TRANSITIONS,
    ProposalStatus,
    SnapshotKind,
    TaskExecution,
    TaskExecutionStatus,
    TaskWorkspace,
)
from senta.governance.audit import AuditLog
from senta.isolation.context import RequestContext
from senta.isolation.sandbox import SandboxPolicy, WorkspaceSandbox, policy_from_config
from senta.isolation.user_guard import ensure_user_access
from senta.storage.base import DocumentRepository

KIND_TASK = "task_execution"
KIND_WORKSPACE = "task_workspace"


class TaskRuntimeService:
    """任务生命周期与工作区管理。docs 为内核级仓储（用户过滤由 API 层包装）。"""

    def __init__(
        self,
        docs: DocumentRepository,
        audit: AuditLog,
        workspace_root: str | Path = "data/workspace",
        policy: SandboxPolicy | None = None,
    ) -> None:
        self._docs = docs
        self._audit = audit
        self._workspace_root = Path(workspace_root)
        self._policy = policy or SandboxPolicy()

    # ---------- 创建 ----------

    def create(
        self,
        context: RequestContext,
        session_id: str = "",
        intent: str = "",
        project_id: str | None = None,
    ) -> TaskExecution:
        """创建任务执行记录 + 独立工作区。project_id 缺省沿用上下文绑定。"""
        project = project_id or context.project_id
        seq = self._docs.count(KIND_TASK, project_id=project or None) + 1
        task_id = f"TK-{secrets.token_hex(8)}"
        execution_id = new_execution_id(project or "global", seq)
        workspace_id = f"WS-{task_id}"
        snapshot_id = f"CS-{task_id}"
        task = TaskExecution(
            task_id=task_id,
            execution_id=execution_id,
            session_id=session_id or context.session_id,
            project_id=project,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            identity_id=context.identity_id,
            workspace_id=workspace_id,
            context_snapshot_id=snapshot_id,
            intent=intent,
            trace_id=context.audit_payload().get("trace_id", ""),
        )
        self._docs.save(KIND_TASK, task_id, project or None, task.to_dict())
        workspace = TaskWorkspace(
            workspace_id=workspace_id,
            task_id=task_id,
            tenant_id=context.tenant_id,
            user_id=context.user_id,
            relative_path=f"{context.tenant_id}/{context.user_id}/{task_id}",
            quotas=self._policy.model_dump(mode="json"),
        )
        self._docs.save(KIND_WORKSPACE, workspace_id, project or None, workspace.to_dict())
        self._audit.record(
            "task.created", actor=context.identity_id or context.user_id,
            project_id=project or None, entity_type="task_execution", entity_id=task_id,
            payload={**context.audit_payload(), "intent_length": len(intent),
                     "execution_id": execution_id},
            trace_id=task.trace_id or None,
        )
        return task

    # ---------- 读取（双重闸） ----------

    def get(self, context: RequestContext, task_id: str) -> TaskExecution:
        try:
            doc = self._docs.get_by_business_id(KIND_TASK, task_id)
        except NotFoundError:
            raise NotFoundError(f"任务不存在: {task_id}",
                                message_key="error.not_found") from None
        task = TaskExecution.model_validate(doc)
        ensure_user_access(context, task)
        return task

    def list(
        self,
        context: RequestContext,
        project_id: str | None = None,
        session_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
    ) -> list[TaskExecution]:
        rows = self._docs.list(KIND_TASK, project_id=project_id, limit=limit)
        tasks = [TaskExecution.model_validate(r) for r in rows]
        # 服务层再过滤一次（存储层 project_id 作用域之外，用户归属在此收口）
        tasks = [t for t in tasks
                 if t.user_id == context.user_id and t.tenant_id == context.tenant_id]
        if session_id:
            tasks = [t for t in tasks if t.session_id == session_id]
        if status:
            tasks = [t for t in tasks if str(t.status) == status]
        return tasks

    # ---------- 状态迁移 ----------

    def transition(self, context: RequestContext, task_id: str, target: str) -> TaskExecution:
        task = self.get(context, task_id)
        try:
            new_status = TaskExecutionStatus(target)
        except ValueError:
            raise ValidationError(f"非法任务状态: {target}") from None
        allowed = TASK_TRANSITIONS[task.status]
        if new_status not in allowed:
            raise ConflictError(
                f"任务状态不允许迁移: {task.status} -> {new_status.value}"
                f"（可迁移: {[s.value for s in allowed]}）"
            )
        task.status = new_status
        task.touch()
        self._docs.save(KIND_TASK, task_id, task.project_id or None, task.to_dict())
        self._audit.record(
            "task.status_changed", actor=context.identity_id or context.user_id,
            project_id=task.project_id or None, entity_type="task_execution",
            entity_id=task_id, payload={**context.audit_payload(), "to": new_status.value},
        )
        return task

    def cancel(self, context: RequestContext, task_id: str, reason: str = "") -> TaskExecution:
        task = self.get(context, task_id)
        if str(task.status) in ("succeeded", "failed", "canceled"):
            raise ConflictError(f"任务已终态，不可取消: {task.status}")
        task.status = TaskExecutionStatus.CANCELED
        task.cancel_reason = reason or "用户取消"
        task.touch()
        self._docs.save(KIND_TASK, task_id, task.project_id or None, task.to_dict())
        self._audit.record(
            "task.canceled", actor=context.identity_id or context.user_id,
            project_id=task.project_id or None, entity_type="task_execution",
            entity_id=task_id, payload={**context.audit_payload(), "reason": task.cancel_reason},
        )
        return task

    def finish(self, context: RequestContext, task_id: str, result: dict | None = None,
               error: str = "") -> TaskExecution:
        target = "failed" if error else "succeeded"
        task = self.transition(context, task_id, target)
        task.result = result or {}
        task.error = error
        task.touch()
        self._docs.save(KIND_TASK, task_id, task.project_id or None, task.to_dict())
        return task

    # ---------- 工作区 ----------

    def sandbox(self, context: RequestContext, task_id: str,
                capabilities: frozenset[str] | None = None,
                policy: SandboxPolicy | None = None) -> WorkspaceSandbox:
        """取任务沙箱：先过归属闸，再返回绑定到该任务目录的沙箱。

        policy 允许调用方传入更严的任务级配额（只能在创建侧收紧，
        运行中不放宽——放权路径不存在）。
        """
        task = self.get(context, task_id)
        sandbox = WorkspaceSandbox(
            workspace_root=self._workspace_root,
            context=context.with_ids(task_id=task.task_id, session_id=task.session_id,
                                     workspace_id=task.workspace_id),
            task_id=task.task_id,
            policy=policy or self._policy,
            capabilities=capabilities,
        )
        sandbox.ensure_root()
        return sandbox
