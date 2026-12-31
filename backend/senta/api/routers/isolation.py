"""隔离体系 API（1.0.17，SDA-ISO-001/002/003）：任务 / 工作区 / 投影 / 提案。

信封说明（2.0.0，D-117）：全端点统一六字段信封 {ok, data, error, trace_id,
request_id, api_version}；错误出口收口到 app.py 框架异常处理器，本文件只保留
成功侧的局部 ok()（201 状态码需要 JSONResponse）。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse

from senta.api.deps import (
    API_VERSION,
    api_version_of,
    get_capability_broker,
    get_classification_service,
    get_projection_service,
    get_region_audit,
    get_region_policy,
    get_region_resolver,
    get_region_router,
    get_request_context,
    get_task_runtime,
    trace_id_of,
)
from senta.core.errors import NotFoundError
from senta.isolation.classify import ClassificationSignals
from senta.isolation.region import Region

router = APIRouter(prefix="/isolation", dependencies=[Depends(get_request_context)])

def _ctx(request: Request):
    """从路由级依赖注入的 state 取八维上下文（不重复触发认证计数）。"""
    return request.state.context


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or ""


def ok(data, request: Request, status_code: int = 200) -> JSONResponse:
    """成功信封（局部版）：201 等非 200 成功码需要 JSONResponse，无法直接用 deps.ok() dict。

    六字段与 deps.ok() 完全一致；错误出口已收口到 app.py 框架处理器（2.0.0 D-117）。
    """
    return JSONResponse(status_code=status_code, content={
        "ok": True, "data": data, "error": None,
        "trace_id": trace_id_of(request), "request_id": _request_id(request),
        "api_version": api_version_of(request),
    })


# ---------- 任务 ----------


@router.post("/tasks")
def create_task(request: Request, body: dict):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    task = runtime.create(
        context,
        session_id=body.get("session_id", ""),
        intent=body.get("intent", ""),
        project_id=body.get("project_id"),
    )
    return ok(task.to_dict(), request, status_code=201)


@router.get("/tasks")
def list_tasks(request: Request, project_id: str = "", session_id: str = "", status: str = ""):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    tasks = runtime.list(context, project_id=project_id or None,
                         session_id=session_id or None, status=status or None)
    return ok([t.to_dict() for t in tasks], request)


@router.get("/tasks/{task_id}")
def get_task(request: Request, task_id: str):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    task = runtime.get(context, task_id)
    return ok(task.to_dict(), request)


@router.post("/tasks/{task_id}/transition")
def transition_task(request: Request, task_id: str, body: dict):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    task = runtime.transition(context, task_id, body.get("status", ""))
    return ok(task.to_dict(), request)


@router.post("/tasks/{task_id}/cancel")
def cancel_task(request: Request, task_id: str, body: dict):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    task = runtime.cancel(context, task_id, body.get("reason", ""))
    return ok(task.to_dict(), request)


@router.post("/tasks/{task_id}/finish")
def finish_task(request: Request, task_id: str, body: dict):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    task = runtime.finish(context, task_id, result=body.get("result"),
                          error=body.get("error", ""))
    return ok(task.to_dict(), request)


# ---------- 工作区（沙箱） ----------


@router.get("/tasks/{task_id}/workspace")
def list_workspace(request: Request, task_id: str):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    sandbox = runtime.sandbox(context, task_id)
    files = sandbox.list_files()
    return ok({"workspace_id": f"WS-{task_id}", "files": files,
               "policy_fingerprint": sandbox.policy_fingerprint()}, request)


@router.post("/tasks/{task_id}/workspace/files")
def write_workspace_file(request: Request, task_id: str, body: dict):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    sandbox = runtime.sandbox(context, task_id)
    path = sandbox.write_text(body.get("path", ""), body.get("content", ""))
    return ok({"path": path}, request, status_code=201)


@router.get("/tasks/{task_id}/workspace/files")
def read_workspace_file(request: Request, task_id: str, path: str = Query(...)):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    sandbox = runtime.sandbox(context, task_id)
    content = sandbox.read_text(path)
    return ok({"path": path, "content": content}, request)


@router.delete("/tasks/{task_id}/workspace/files")
def delete_workspace_file(request: Request, task_id: str, path: str = Query(...)):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    sandbox = runtime.sandbox(context, task_id)
    sandbox.delete(path)
    return ok({"path": path, "deleted": True}, request)


# ---------- 受控只读投影 ----------


@router.post("/tasks/{task_id}/snapshots/user-graph")
def create_user_graph_snapshot(request: Request, task_id: str):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    projection = get_projection_service(request)
    task = runtime.get(context, task_id)
    items = request.app.state.profile_service.list_items(
        task.project_id, user_id=context.user_id,
    ) if task.project_id else []
    task_context = context.for_task(task.task_id, task.session_id, task.workspace_id)
    snapshot = projection.snapshot_user_graph(task_context, items)
    return ok(snapshot.to_dict(), request, status_code=201)


@router.post("/tasks/{task_id}/snapshots/core-context")
def create_core_context_snapshot(request: Request, task_id: str, body: dict):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    projection = get_projection_service(request)
    task = runtime.get(context, task_id)
    task_context = context.for_task(task.task_id, task.session_id, task.workspace_id)
    snapshot = projection.snapshot_core_context(task_context, body.get("context", {}))
    return ok(snapshot.to_dict(), request, status_code=201)


@router.get("/snapshots/{snapshot_id}")
def get_snapshot(request: Request, snapshot_id: str):
    projection = get_projection_service(request)
    context = _ctx(request)
    snapshot = projection.get_snapshot(context, snapshot_id)
    return ok(snapshot.to_dict(), request)


@router.get("/tasks/{task_id}/snapshots")
def list_snapshots(request: Request, task_id: str):
    projection = get_projection_service(request)
    context = _ctx(request)
    snapshots = projection.list_snapshots(context, task_id=task_id)
    return ok([s.to_dict() for s in snapshots], request)


# ---------- 画像变更提案（任务只能提，用户才能决） ----------


@router.post("/tasks/{task_id}/profile-proposals")
def create_proposal(request: Request, task_id: str, body: dict):
    runtime = get_task_runtime(request)
    context = _ctx(request)
    projection = get_projection_service(request)
    task = runtime.get(context, task_id)
    task_context = context.for_task(task.task_id, task.session_id, task.workspace_id)
    proposal = projection.propose_profile_update(
        task_context,
        statement=body.get("statement", ""),
        kind=body.get("kind", "explicit_preference"),
        reason=body.get("reason", ""),
        target_item_id=body.get("target_item_id", ""),
    )
    return ok(proposal.to_dict(), request, status_code=201)


@router.get("/profile-proposals")
def list_proposals(request: Request, status: str = ""):
    projection = get_projection_service(request)
    context = _ctx(request)
    proposals = projection.list_proposals(context, status=status)
    return ok(proposals, request)


@router.post("/profile-proposals/{proposal_id}/decide")
def decide_proposal(request: Request, proposal_id: str, body: dict):
    projection = get_projection_service(request)
    context = _ctx(request)
    proposal = projection.decide_proposal(
        context, proposal_id, approve=bool(body.get("approve")),
        note=body.get("note", ""),
    )
    return ok(proposal.to_dict(), request)


@router.post("/profile-proposals/{proposal_id}/apply")
def apply_proposal(request: Request, proposal_id: str):
    projection = get_projection_service(request)
    context = _ctx(request)
    item = projection.apply_proposal(context, proposal_id)
    return ok(item.to_dict(), request)


# ---------- 自动分权与任务分级（SDA-GOV-006） ----------


@router.post("/tasks/{task_id}/classify")
def classify_task(request: Request, task_id: str, body: dict):
    runtime = get_task_runtime(request)
    service = get_classification_service(request)
    context = _ctx(request)
    runtime.get(context, task_id)  # 归属闸：只能给自己的任务分级
    # 用户输入只作为信号，等级由服务端判定（不可伪造 risk_level）
    signals = ClassificationSignals(**{
        k: v for k, v in (body or {}).items()
        if k in ClassificationSignals.model_fields
    })
    record, profile = service.classify_task(context, task_id, signals)
    return ok({"classification": record.to_dict(), "profile": profile.model_dump(mode="json")}, request, status_code=201)


@router.get("/tasks/{task_id}/classification")
def get_classification(request: Request, task_id: str):
    service = get_classification_service(request)
    context = _ctx(request)
    record = service.get(context, task_id)
    if record is None:
        raise NotFoundError(f"任务未分级: {task_id}")
    return ok(record.to_dict(), request)


# ---------- 高风险能力 Broker（SDA-GOV-007） ----------


@router.post("/capabilities/requests")
def request_capability(request: Request, body: dict):
    broker = get_capability_broker(request)
    context = _ctx(request)
    grant = broker.request(context, body.get("task_id", ""),
                           body.get("capability", ""), body.get("reason", ""))
    return ok(grant.to_dict(), request, status_code=201)


@router.post("/capabilities/grants/{grant_id}/grant")
def grant_capability(request: Request, grant_id: str, body: dict):
    broker = get_capability_broker(request)
    context = _ctx(request)
    grant = broker.grant(context, grant_id, decided_by=body.get("decided_by", ""),
                         note=body.get("note", ""))
    return ok(grant.to_dict(), request)


@router.post("/capabilities/grants/{grant_id}/revoke")
def revoke_capability(request: Request, grant_id: str, body: dict):
    broker = get_capability_broker(request)
    context = _ctx(request)
    grant = broker.revoke(context, grant_id, body.get("reason", ""))
    return ok(grant.to_dict(), request)


@router.get("/capabilities/grants")
def list_capability_grants(request: Request, task_id: str = ""):
    broker = get_capability_broker(request)
    context = _ctx(request)
    grants = broker.list_grants(context, task_id=task_id)
    return ok([g.to_dict() for g in grants], request)


# ---------- 区域模型路由（SDA-GOV-008） ----------


@router.get("/region/policy")
def get_region_policy_view(request: Request):
    policy = get_region_policy(request)
    return ok(policy.model_dump(mode="json"), request)


@router.post("/region/resolve")
def resolve_region(request: Request, body: dict):
    resolver = get_region_resolver(request)
    context = _ctx(request)
    resolution = resolver.resolve(
        user_choice=body.get("user_choice", ""),
        tenant_region=body.get("tenant_region", ""),
        ip=body.get("ip", ""),
        compliance_allows_user_choice=bool(body.get("compliance_allows_user_choice", True)),
    )
    # 注意：响应不回显原始 IP（只回脱敏哈希）
    return ok(resolution.audit_payload(), request)


@router.post("/region/route")
def route_region(request: Request, body: dict):
    router_svc = get_region_router(request)
    resolver = get_region_resolver(request)
    audit = get_region_audit(request)
    context = _ctx(request)
    resolution = resolver.resolve(
        user_choice=body.get("user_choice", ""),
        tenant_region=body.get("tenant_region", ""),
        ip=body.get("ip", ""),
        compliance_allows_user_choice=bool(body.get("compliance_allows_user_choice", True)),
    )
    adapters = list(body.get("adapters", []))
    sensitive = bool(body.get("sensitive", False))
    ordered, reasons = router_svc.order_adapters(resolution, adapters, sensitive=sensitive)
    selected = ordered[0] if ordered else ""
    selected_region = router_svc.region_of(selected) if selected else str(Region.UNKNOWN)
    fallback_reason = "; ".join(reasons)
    audit.record(context, resolution, selected_region, selected or "none",
                 fallback_reason=fallback_reason, policy=router_svc.policy)
    return ok({
        "region": resolution.audit_payload(),
        "ordered_adapters": ordered,
        "selected": selected,
        "selected_region": selected_region,
        "reasons": reasons,
        "policy_version": router_svc.policy.policy_version,
    }, request)
