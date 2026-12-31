"""Decision Context File 导入导出与数据管理 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse

from senta.api.deps import ensure_project_tenant, get_kernel, ok, require_api_key
from senta.io import DataManager, DecisionContextFile

router = APIRouter(dependencies=[Depends(require_api_key)])


def _ensure_project(request: Request, project_id: str) -> None:
    """项目存在性 + 租户校验（D-080）。"""
    ensure_project_tenant(request, get_kernel(request).get_project(project_id))


def _ensure_project_for_import(request: Request, project_id: str) -> None:
    """导入专用（D-080）：软删项目也允许导入（删除→再导入的恢复语义），
    但文档必须存在且租户匹配——跨租户导入仍 403，不泄露存在性。"""
    from senta.domain.project import Project

    doc = get_kernel(request).docs.get_by_business_id("project", project_id)
    ensure_project_tenant(request, Project.model_validate(doc))


@router.get("/decisions/{decision_id}/export")
def export_decision(request: Request, decision_id: str, format: str = "json"):
    kernel = get_kernel(request)
    decision = kernel.get_decision(decision_id)
    ensure_project_tenant(request, kernel.get_project(decision.project_id))
    files = DecisionContextFile(kernel)
    if format == "markdown":
        return PlainTextResponse(files.export_markdown(decision_id), media_type="text/markdown")
    if format == "brief":
        return PlainTextResponse(files.export_brief(decision_id))
    return PlainTextResponse(files.export_json(decision_id), media_type="application/json")


@router.post("/decisions/import")
def import_decision(request: Request, body: dict):
    """导入决策档案。

    归属边界（2026-11-07 安全修复）：
    * 目标项目归属由 ``_ensure_project_for_import`` 校验，跨租户导入 403；
    * 导出文件里的所有 ID 一律视为不可信输入，``DecisionContextFile.import_json``
      会为目标项目重新分配 decision_id / internal_id / result_id，作为独立副本
      落库，绝不复用输入 ID 覆盖既有实体（旧实现会改挂他人决策归属）。
    """
    from senta.core.errors import ValidationError

    project_id = body.get("project_id")
    payload = body.get("payload")
    if not project_id or payload is None:
        raise ValidationError("导入需要 project_id 与 payload")
    _ensure_project_for_import(request, project_id)
    files = DecisionContextFile(get_kernel(request))
    result = files.import_json(project_id, payload)
    return ok(result, request)


@router.get("/projects/{project_id}/export")
def export_project(request: Request, project_id: str):
    _ensure_project(request, project_id)
    manager = DataManager(get_kernel(request))
    return PlainTextResponse(manager.export_project_json(project_id), media_type="application/json")


@router.delete("/projects/{project_id}/data")
def delete_data(request: Request, project_id: str):
    _ensure_project(request, project_id)
    manager = DataManager(get_kernel(request))
    return ok(manager.delete_user_data(project_id), request)


@router.post("/projects/{project_id}/backups")
def create_backup(request: Request, project_id: str, body: dict | None = None):
    _ensure_project(request, project_id)
    manager = DataManager(get_kernel(request))
    return ok(manager.backup(project_id, (body or {}).get("label", "")), request)


@router.get("/projects/{project_id}/backups")
def list_backups(request: Request, project_id: str):
    _ensure_project(request, project_id)
    manager = DataManager(get_kernel(request))
    return ok(manager.list_backups(project_id), request)


@router.post("/backups/{backup_id}/restore")
def restore_backup(request: Request, backup_id: str):
    kernel = get_kernel(request)
    backup = kernel.docs.get_by_business_id("backup", backup_id)  # 不存在即 404
    # 项目可能已被软删除；用导入同款校验：文档必须存在且租户匹配，而不是 get_project
    # 直接 404 —— 那会让"删除后可恢复"的承诺落空。
    _ensure_project_for_import(request, backup["project_id"])
    manager = DataManager(kernel)
    return ok(manager.restore(backup_id), request)


@router.get("/schemas/{name}")
def get_schema(request: Request, name: str):
    from senta.api.schemas import SCHEMA_REGISTRY

    if name not in SCHEMA_REGISTRY:
        from senta.core.errors import NotFoundError

        raise NotFoundError(f"未知 Schema: {name}（可用: {sorted(SCHEMA_REGISTRY)}")
    return ok(SCHEMA_REGISTRY[name](), request)
