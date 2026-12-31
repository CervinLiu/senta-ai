"""执行 API：计划/任务/审批/回执。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import (
    ensure_project_tenant,
    get_kernel,
    ok,
    require_api_key,
)
from senta.agent import MockExecutor
from senta.framework.extensions import handoff_note

router = APIRouter(dependencies=[Depends(require_api_key)])


def _ensure_plan_tenant(request: Request, kernel, plan_id: str) -> None:
    """计划归属链（D-080）：plan.project_id → project → 租户校验。"""
    plan = kernel.get_plan(plan_id)
    ensure_project_tenant(request, kernel.get_project(plan.project_id))


def _ensure_decision_tenant(request: Request, kernel, decision_id: str) -> None:
    """决策归属链（D-080）：decision_context.project_id → project → 租户校验。"""
    decision = kernel.get_decision(decision_id)
    ensure_project_tenant(request, kernel.get_project(decision.project_id))


def _actor(request: Request) -> str:
    """审计归因只使用已认证主体，不能信任 body 中的 actor 字段。"""
    principal = getattr(request.state, "principal", None)
    return getattr(principal, "label", "authenticated:unknown")


def _plan_id_for_approval(kernel, approval_id: str) -> str | None:
    """审批嵌入 execution_plan；先找到其计划，才可做租户校验与状态迁移。"""
    for row in kernel.docs.list("execution_plan", limit=10**6):
        if any(item.get("approval_id") == approval_id for item in row.get("approvals", [])):
            return row.get("plan_id")
    return None


@router.post("/decisions/{decision_id}/plan")
def create_plan(request: Request, decision_id: str, body: dict | None = None):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    result = kernel.get_result(decision_id)
    if result is None:
        from senta.core.errors import SDAError

        raise SDAError("请先 evaluate 生成决策结果")
    from senta.agent import PlanBuilder

    builder = PlanBuilder(kernel)
    plan = builder.build_from_result(decision_id, result, title=(body or {}).get("title", ""))
    return ok(plan.to_dict(), request)


@router.get("/plans/{plan_id}")
def get_plan(request: Request, plan_id: str):
    kernel = get_kernel(request)
    _ensure_plan_tenant(request, kernel, plan_id)
    return ok(kernel.get_plan(plan_id).to_dict(), request)


@router.post("/plans/{plan_id}/tasks")
def upsert_task(request: Request, plan_id: str, body: dict):
    """简化实现：整计划任务列表覆盖式更新（生产版应做任务级 CRUD）。"""
    kernel = get_kernel(request)
    _ensure_plan_tenant(request, kernel, plan_id)
    from senta.domain.execution import PlanTask

    tasks = [
        PlanTask(task_id=f"T{i + 1:02d}", plan_id=plan_id, **t)
        for i, t in enumerate(body.get("tasks", []))
    ]
    kernel.update_plan_tasks(plan_id, tasks)
    return ok(kernel.get_plan(plan_id).to_dict(), request)


@router.post("/tasks/{plan_id}/{task_id}/execute")
def execute_task(request: Request, plan_id: str, task_id: str, body: dict):
    kernel = get_kernel(request)
    _ensure_plan_tenant(request, kernel, plan_id)
    plan = kernel.get_plan(plan_id)
    task = next((item for item in plan.tasks if item.task_id == task_id), None)
    if task is None:
        from senta.core.errors import NotFoundError

        raise NotFoundError(f"任务不存在: {task_id}")
    competition = request.app.state.config.get("competition", {}).get("enabled", False)
    executor = body.get("executor", "mock")

    # 高/中风险任务必须存在该任务已批准的审批记录；不得相信客户端提交的
    # approved 布尔值。审批由下方单独端点显式创建、决定并留痕。
    # 2026-11-08（F29.2）：判定提前到执行器分支之前，mock 与 capability 共用
    # 同一个结论，避免"分支里各自判定"形成两套口径。
    connector_calls: list[dict] = []
    is_approved = any(
        approval.task_id == task_id and str(approval.status) == "approved"
        for approval in plan.approvals
    )
    if task.approval_required and not is_approved:
        from senta.core.errors import HighRiskBlockedError

        raise HighRiskBlockedError(
            "任务尚未获得有效审批",
            details={"task_id": task_id, "reason": "approval_required"},
        )

    if executor == "mock":
        fn = MockExecutor()
        execution_mode = "simulation"
        external_side_effects = False
    elif executor == "human":
        # HumanExecutor 的返回仅代表“待人处理”；旧实现仍由内核将其记为
        # succeeded，形成虚假的完成回执。没有真实人类回执回写器时只能如实
        # 返回交接态，不创建 execution_receipt 或改变任务为已完成。
        return ok({
            "plan_id": plan_id,
            "task_id": task_id,
            "status": "pending_human",
            "execution_mode": "human_handoff",
            "external_side_effects": False,
            "assignee": body.get("assignee", "unassigned"),
            "note": "已创建人类交接意图；尚无真实完成回执，任务状态未被标记为 succeeded。",
            # F33.5：给外部 Agent / 接手人一份状态与续接说明，免于重述背景
            "handoff": handoff_note(
                decision_id=plan.decision_id or "",
                current_stage="execution_handoff",
                status="pending_human",
            ),
        }, request)
    elif executor == "capability":
        # F29.2：按能力挑连接器，而不是把平台名写死在调用处。
        # 这条分支让"能力选择"成为真实业务路径，而不只是接口层的摆设。
        from senta.core.errors import NotFoundError, SDAError, ValidationError
        from senta.framework.extensions import select_connector

        capability = str(body.get("capability") or "").strip()
        if not capability:
            raise ValidationError(
                "executor=capability 时必须指定 capability",
                details={"field": "capability"},
            )
        invoker = getattr(request.app.state, "invoker", None)
        if invoker is None:
            raise SDAError("当前进程未装配连接器调用器，无法按能力执行")
        picked = select_connector(invoker.registry.list_capabilities(), capability)
        selected = picked.get("selected")
        if not selected:
            # 没有可用连接器时如实说「没有」，绝不悄悄换成别的渠道
            raise NotFoundError(
                f"没有连接器声明能力「{capability}」",
                details={"capability": capability,
                         "reason": picked.get("reason") or "无匹配连接器"},
            )
        manifest = invoker.registry.get(selected)
        external_side_effects = not (
            manifest.provider == "internal" or manifest.data_destination == "internal_mock"
        )
        execution_mode = "connector"
        approved_now = not task.approval_required or is_approved

        def _run_connector(payload, _capability=capability):
            outcome = invoker.invoke_by_capability(
                _capability, dict(payload or {}),
                approved=approved_now,
                idempotency_key=f"{plan_id}:{task_id}",
            )
            if outcome.get("status") != "succeeded":
                raise RuntimeError(
                    outcome.get("reason") or outcome.get("error") or "连接器执行未成功"
                )
            connector_calls.append(outcome)
            return outcome.get("output") or {}

        fn = _run_connector
    else:
        from senta.core.errors import SDAError

        raise SDAError(f"未知执行器: {executor}（可选 mock/human/capability）")

    receipt = kernel.execute_task(
        plan_id, task_id, executor=fn, approved=not task.approval_required or is_approved,
        external_execution_allowed=not competition,
    )
    data = receipt.to_dict()
    # F29.3：执行结果必须能回到证据、决策与复盘，而不是只留一条回执。
    # 回写失败不影响本次执行结论，但要如实写进响应，不能装作写过。
    try:
        from senta.connectors.writeback import write_back

        data["write_back"] = write_back(
            kernel,
            project_id=plan.project_id,
            receipt=receipt,
            task_id=task_id,
            title=getattr(task, "title", "") or task_id,
            decision_id=getattr(plan, "decision_id", "") or None,
        )
    except Exception as exc:  # noqa: BLE001 —— 回写异常不得吞掉执行结果，但要说清
        data["write_back"] = {
            "written_to": [],
            "error": f"{type(exc).__name__}: {exc}",
            "note": "回写失败：执行结果本身有效，但证据/事实未登记。",
        }
    data.update({
        "execution_mode": execution_mode,
        "external_side_effects": external_side_effects,
        "status_semantics": (
            "模拟执行完成；未调用外部系统。"
            if execution_mode == "simulation"
            else "经连接器执行；结果见 connector_receipts，外部副作用已如实标注。"
        ),
    })
    if execution_mode == "connector":
        data["connector_receipts"] = connector_calls
    return ok(data, request)


@router.post("/plans/{plan_id}/tasks/{task_id}/approvals")
def request_task_approval(request: Request, plan_id: str, task_id: str, body: dict | None = None):
    """为任务显式建立待决定审批，不以执行请求隐式创建或批准。"""
    kernel = get_kernel(request)
    _ensure_plan_tenant(request, kernel, plan_id)
    plan = kernel.get_plan(plan_id)
    if not any(item.task_id == task_id for item in plan.tasks):
        from senta.core.errors import NotFoundError

        raise NotFoundError(f"任务不存在: {task_id}")
    approval = kernel.request_approval(
        plan_id, task_id, (body or {}).get("reason", "用户请求执行确认"),
    )
    kernel.audit.record(
        "approval.requested_by_authenticated_actor", actor=_actor(request),
        project_id=plan.project_id, entity_id=approval.approval_id,
        payload={"plan_id": plan_id, "task_id": task_id},
    )
    return ok(approval.to_dict(), request)


@router.post("/approvals/{approval_id}/decide")
def decide_approval(request: Request, approval_id: str, body: dict):
    kernel = get_kernel(request)
    from senta.core.errors import NotFoundError

    plan_id = _plan_id_for_approval(kernel, approval_id)
    if plan_id is None:
        raise NotFoundError(f"审批不存在: {approval_id}")
    _ensure_plan_tenant(request, kernel, plan_id)
    approval = kernel.decide_approval(
        approval_id, approve=bool(body.get("approved", False)),
        decided_by=_actor(request), note=body.get("note", ""),
    )
    return ok(approval.to_dict(), request)


@router.post("/plans/{plan_id}/tasks/{task_id}/revoke")
def revoke_task(request: Request, plan_id: str, task_id: str, body: dict | None = None):
    """撤销任务（SDA-AGT-003）：仅未终态执行任务可撤；撤销留痕不可静默。"""
    kernel = get_kernel(request)
    _ensure_plan_tenant(request, kernel, plan_id)
    body = body or {}
    plan = kernel.revoke_task(
        plan_id, task_id,
        reason=body.get("reason", ""),
        revoked_by=_actor(request),
    )
    task = next(t for t in plan.tasks if t.task_id == task_id)
    return ok({"plan_id": plan_id, "task_id": task_id,
               "status": str(task.status), "revoke_reason": task.revoke_reason},
              request)


@router.post("/decisions/{decision_id}/retrospect")
def create_retrospect(request: Request, decision_id: str, body: dict):
    """执行后复盘（SDA-AGT-003）：预期快照 vs 实际结果，教训回写决策上下文。"""
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    retrospect = kernel.create_retrospect(
        decision_id,
        plan_id=body.get("plan_id"),
        actual_outcome=body.get("actual_outcome", ""),
        actual_result=body.get("actual_result", ""),
        observations=body.get("observations", []),
        metrics=body.get("metrics", {}),
        lessons=body.get("lessons", []),
        rating=body.get("rating"),
        created_by=_actor(request),
    )
    return ok(retrospect.to_dict(), request)


@router.get("/decisions/{decision_id}/retrospects")
def list_retrospects(request: Request, decision_id: str):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    return ok([r.to_dict() for r in kernel.list_retrospects(decision_id)],
              request)


@router.get("/executions/{execution_id}")
def get_execution(request: Request, execution_id: str):
    kernel = get_kernel(request)
    rows = kernel.docs.list("execution_receipt", filters={"execution_id": execution_id}, limit=1)
    if not rows:
        from senta.core.errors import NotFoundError

        raise NotFoundError(f"执行回执不存在: {execution_id}")
    _ensure_plan_tenant(request, kernel, rows[0].get("plan_id", ""))
    return ok(rows[0], request)
