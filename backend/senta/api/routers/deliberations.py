"""群体决策审议 API：视角档案 CRUD + 审议创建/运行/综合/分歧/审计。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import ensure_project_tenant, get_kernel, ok, require_api_key

router = APIRouter(dependencies=[Depends(require_api_key)])


def get_orchestrator(request: Request):
    from senta.deliberation import DeliberationOrchestrator

    orchestrator = getattr(request.app.state, "orchestrator", None)
    if orchestrator is None:
        orchestrator = DeliberationOrchestrator(get_kernel(request), request.app.state.gateway)
        request.app.state.orchestrator = orchestrator
    return orchestrator


def _ensure_perspective_tenant(request: Request, orchestrator, perspective_id: str) -> None:
    """视角档案归属链（D-080）：profile.project_id → project → 租户校验。"""
    profile = orchestrator.get_perspective(perspective_id)
    ensure_project_tenant(request, get_kernel(request).get_project(profile.project_id))


def _ensure_deliberation_tenant(request: Request, orchestrator, deliberation_id: str) -> None:
    """审议归属链（D-080）：deliberation.project_id → project → 租户校验。"""
    deliberation = orchestrator.get_deliberation(deliberation_id)
    ensure_project_tenant(request, get_kernel(request).get_project(deliberation.project_id))


def _ensure_decision_accepts_recommendation(decision) -> None:
    """拒绝理解后不得进入审议：与评估、比较共用同一口径。"""
    from senta.core.errors import SDAError

    if str(decision.status) == "rejected":
        raise SDAError(
            "用户已明确拒绝当前理解，未重新确认前不能审议",
            details={"decision_id": decision.decision_id, "status": "rejected"},
        )


# ================= 视角档案 =================


@router.get("/projects/{project_id}/perspectives")
def list_perspectives(request: Request, project_id: str):
    orchestrator = get_orchestrator(request)
    ensure_project_tenant(request, get_kernel(request).get_project(project_id))
    profiles = orchestrator.list_perspectives(project_id)
    return ok({"perspectives": [p.to_dict() for p in profiles]}, request)


@router.post("/projects/{project_id}/perspectives")
def create_perspective(request: Request, project_id: str, body: dict):
    orchestrator = get_orchestrator(request)
    ensure_project_tenant(request, get_kernel(request).get_project(project_id))
    profile = orchestrator.create_perspective(
        project_id, name=body.get("name", ""),
        description=body.get("description", ""),
        variables=body.get("variables"),
        dimension_weights=body.get("dimension_weights"),
        source=body.get("source", "user_selected"),
    )
    return ok(profile.to_dict(), request)


@router.get("/perspectives/{perspective_id}")
def get_perspective(request: Request, perspective_id: str):
    orchestrator = get_orchestrator(request)
    _ensure_perspective_tenant(request, orchestrator, perspective_id)
    return ok(orchestrator.get_perspective(perspective_id).to_dict(), request)


@router.patch("/perspectives/{perspective_id}")
def patch_perspective(request: Request, perspective_id: str, body: dict):
    orchestrator = get_orchestrator(request)
    _ensure_perspective_tenant(request, orchestrator, perspective_id)
    changes = {k: v for k, v in body.items() if not k.startswith("_")}
    profile = orchestrator.patch_perspective(perspective_id, **changes)
    return ok(profile.to_dict(), request)


@router.delete("/perspectives/{perspective_id}")
def delete_perspective(request: Request, perspective_id: str):
    orchestrator = get_orchestrator(request)
    _ensure_perspective_tenant(request, orchestrator, perspective_id)
    orchestrator.delete_perspective(perspective_id)
    return ok({"perspective_id": perspective_id, "deleted": True}, request)


# ================= 审议 =================


@router.post("/decisions/{decision_id}/deliberations")
def create_deliberation(request: Request, decision_id: str, body: dict | None = None):
    orchestrator = get_orchestrator(request)
    decision = get_kernel(request).get_decision(decision_id)
    ensure_project_tenant(request, get_kernel(request).get_project(decision.project_id))
    _ensure_decision_accepts_recommendation(decision)
    body = body or {}
    deliberation = orchestrator.create_deliberation(
        decision_id,
        perspective_ids=body.get("perspective_ids"),
        assignments=body.get("assignments"),
        title=body.get("title", ""),
    )
    return ok(deliberation.to_dict(), request)


@router.get("/decisions/{decision_id}/deliberations")
def list_deliberations(request: Request, decision_id: str):
    orchestrator = get_orchestrator(request)
    decision = get_kernel(request).get_decision(decision_id)
    ensure_project_tenant(request, get_kernel(request).get_project(decision.project_id))
    rows = orchestrator.list_deliberations(decision_id=decision_id)
    return ok({"deliberations": [d.to_dict() for d in rows]}, request)


@router.get("/deliberations/{deliberation_id}")
def get_deliberation(request: Request, deliberation_id: str):
    orchestrator = get_orchestrator(request)
    _ensure_deliberation_tenant(request, orchestrator, deliberation_id)
    deliberation = orchestrator.get_deliberation(deliberation_id)
    responses = orchestrator.list_responses(deliberation_id)
    consensus = orchestrator.get_consensus(deliberation_id)
    return ok({
        "deliberation": deliberation.to_dict(),
        "responses": [r.to_dict() for r in responses],
        "consensus": consensus.to_dict() if consensus else None,
    }, request)


@router.post("/deliberations/{deliberation_id}/run")
def run_deliberation(request: Request, deliberation_id: str, body: dict | None = None):
    orchestrator = get_orchestrator(request)
    _ensure_deliberation_tenant(request, orchestrator, deliberation_id)
    deliberation_doc = orchestrator.get_deliberation(deliberation_id)
    _ensure_decision_accepts_recommendation(
        get_kernel(request).get_decision(deliberation_doc.decision_id)
    )
    resume = bool((body or {}).get("resume", False))
    deliberation = orchestrator.run(deliberation_id, resume=resume)
    return ok(deliberation.to_dict(), request)


@router.post("/deliberations/{deliberation_id}/cancel")
def cancel_deliberation(request: Request, deliberation_id: str):
    orchestrator = get_orchestrator(request)
    _ensure_deliberation_tenant(request, orchestrator, deliberation_id)
    deliberation = orchestrator.cancel(deliberation_id)
    return ok(deliberation.to_dict(), request)


@router.post("/deliberations/{deliberation_id}/synthesize")
def synthesize_deliberation(request: Request, deliberation_id: str):
    orchestrator = get_orchestrator(request)
    _ensure_deliberation_tenant(request, orchestrator, deliberation_id)
    result = orchestrator.synthesize(deliberation_id)
    return ok(result, request)


@router.get("/deliberations/{deliberation_id}/dissent")
def get_dissent(request: Request, deliberation_id: str):
    orchestrator = get_orchestrator(request)
    _ensure_deliberation_tenant(request, orchestrator, deliberation_id)
    dissent = orchestrator.get_dissent(deliberation_id)
    return ok(dissent.to_dict(), request)


@router.get("/deliberations/{deliberation_id}/audit")
def get_deliberation_audit(request: Request, deliberation_id: str):
    orchestrator = get_orchestrator(request)
    _ensure_deliberation_tenant(request, orchestrator, deliberation_id)
    events = orchestrator.list_audit_events(deliberation_id)
    return ok({"events": [e.to_dict() for e in events]}, request)
