"""自动化 API：创建/暂停/恢复/运行记录。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import ensure_project_tenant, get_kernel, get_tenant, ok, require_api_key
from senta.core.errors import ValidationError

router = APIRouter(dependencies=[Depends(require_api_key)])


def _ensure_automation_tenant(request: Request, automation_id: str) -> None:
    """自动化归属链（D-080）：automation.project_id → project → 租户校验。"""
    kernel = get_kernel(request)
    doc = kernel.docs.get_by_business_id("automation", automation_id)
    ensure_project_tenant(request, kernel.get_project(doc["project_id"]))


@router.post("/automations")
def create_automation(request: Request, body: dict):
    scheduler = request.app.state.scheduler
    trigger = body.get("trigger")
    if not isinstance(body.get("project_id"), str) or not body["project_id"]:
        raise ValidationError("project_id 必须是非空字符串")
    if not isinstance(trigger, dict) or not isinstance(trigger.get("kind"), str):
        raise ValidationError("trigger 必须包含字符串 kind 和结构化 spec")
    ensure_project_tenant(request, get_kernel(request).get_project(body["project_id"]))
    automation = scheduler.create(
        project_id=body["project_id"],
        name=body.get("name", "未命名自动化"),
        trigger_kind=trigger["kind"],
        trigger_spec=trigger.get("spec", {}),
        action=body.get("action", {}),
    )
    return ok(automation.to_dict(), request)


@router.get("/automations")
def list_automations(request: Request, project_id: str):
    scheduler = request.app.state.scheduler
    ensure_project_tenant(request, get_kernel(request).get_project(project_id))
    return ok([a.to_dict() for a in scheduler.list(project_id)], request)


@router.patch("/automations/{automation_id}")
def patch_automation(request: Request, automation_id: str, body: dict):
    scheduler = request.app.state.scheduler
    _ensure_automation_tenant(request, automation_id)
    # 只接受明确的管理动作；不能把 cancel 之类未知值当成 resume 悄悄复活自动化。
    action = body.get("action", "pause")
    if action not in {"pause", "resume"}:
        raise ValidationError(
            "不支持的自动化管理动作",
            details={"field": "action", "allowed": ["pause", "resume"]},
        )
    if action == "pause":
        automation = scheduler.pause(automation_id)
    else:
        doc = scheduler.kernel.docs.get_by_business_id("automation", automation_id)
        scheduler.validate_action_targets(doc.get("action") or {}, doc["project_id"], automation_id)
        automation = scheduler.resume(automation_id)
    return ok(automation.to_dict(), request)


@router.post("/automations/tick")
def tick(request: Request):
    scheduler = request.app.state.scheduler
    # 认证后的 tenant_id 由 get_tenant 从 Principal 派生，不信任 X-Tenant-Id。
    runs = scheduler.tick(tenant_id=get_tenant(request))
    return ok([r.to_dict() for r in runs], request)


@router.get("/automations/{automation_id}/runs")
def runs(request: Request, automation_id: str):
    scheduler = request.app.state.scheduler
    _ensure_automation_tenant(request, automation_id)
    doc = scheduler.kernel.docs.get_by_business_id("automation", automation_id)
    return ok([r.to_dict() for r in scheduler.runs(doc["project_id"])], request)
