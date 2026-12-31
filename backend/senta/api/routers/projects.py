"""项目/会话/消息 API。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import (
    ensure_project_tenant,
    get_kernel,
    get_tenant,
    ok,
    require_api_key,
)
from senta.conversation import ConversationPipeline, Extractor
from senta.framework.extensions import deletion_notice

router = APIRouter(dependencies=[Depends(require_api_key)])


@router.post("/projects")
def create_project(request: Request, body: dict):
    kernel = get_kernel(request)
    project = kernel.create_project(
        name=body.get("name", "未命名项目"),
        description=body.get("description", ""),
        tenant_id=get_tenant(request),
        tags=body.get("tags"),
    )
    return ok(project.to_dict(), request)


@router.get("/projects")
def list_projects(request: Request, limit: int = 100):
    kernel = get_kernel(request)
    projects = kernel.list_projects(limit=limit, tenant_id=get_tenant(request))
    return ok([p.to_dict() for p in projects], request)


@router.get("/projects/{project_id}")
def get_project(request: Request, project_id: str):
    kernel = get_kernel(request)
    project = kernel.get_project(project_id)
    ensure_project_tenant(request, project)
    return ok(project.to_dict(), request)


@router.patch("/projects/{project_id}")
def patch_project(request: Request, project_id: str, body: dict):
    kernel = get_kernel(request)
    # 必须先做归属校验再持久化；旧顺序会让越权 PATCH 先写入、后返回 403。
    ensure_project_tenant(request, kernel.get_project(project_id))
    allowed = {"name", "description", "tags", "metadata", "status"}
    fields = {k: v for k, v in body.items() if k in allowed}
    project = kernel.patch_project(project_id, **fields)
    return ok(project.to_dict(), request)


@router.delete("/projects/{project_id}")
def delete_project(request: Request, project_id: str):
    kernel = get_kernel(request)
    ensure_project_tenant(request, kernel.get_project(project_id))
    kernel.delete_project(project_id)
    # F35.3：删除必须如实告知保留范围，不能只说「已删除」让用户以为一切归零
    return ok({
        "deleted": project_id,
        "notice": deletion_notice(backup_retained=True, audit_retained=True),
    }, request)


@router.post("/projects/{project_id}/conversations")
def create_conversation(request: Request, project_id: str, body: dict):
    kernel = get_kernel(request)
    ensure_project_tenant(request, kernel.get_project(project_id))
    conversation = kernel.create_conversation(project_id, title=body.get("title", ""))
    return ok(conversation.to_dict(), request)


@router.post("/conversations/{conversation_id}/messages")
def post_message(request: Request, conversation_id: str, body: dict):
    kernel = get_kernel(request)
    conversation = kernel.get_conversation(conversation_id)
    ensure_project_tenant(request, kernel.get_project(conversation.project_id))
    pipeline = ConversationPipeline(
        kernel,
        Extractor(gateway=getattr(request.app.state, "gateway", None)),
        profile_service=getattr(request.app.state, "profile_service", None),
    )
    # 2.0.0（D-117）：删除内联 try/except 信封——SDAError 直接抛出，
    # 由 app.py 统一异常处理器收口（code→status 映射 + 六字段信封 + 脱敏）。
    # 旧代码把全部 SDAError 一律压成 400，丢失了 not_found→404 等状态区分。
    reply = pipeline.handle_message(
        conversation_id, body.get("content", ""),
        use_model=body.get("use_model", False),
    )
    return ok(reply.model_dump(mode="json"), request)


@router.post("/conversations/{conversation_id}/compress")
def compress(request: Request, conversation_id: str, body: dict | None = None):
    from senta.context import ContextManager
    from senta.context.retrieval import default_retriever

    kernel = get_kernel(request)
    conversation = kernel.get_conversation(conversation_id)
    ensure_project_tenant(request, kernel.get_project(conversation.project_id))
    gateway = getattr(request.app.state, "gateway", None)
    manager = ContextManager(kernel, retriever=default_retriever(gateway, kernel))
    return ok(manager.compress_conversation(conversation_id, (body or {}).get("label", "")),
              request)


@router.get("/projects/{project_id}/context")
def get_context(request: Request, project_id: str, query: str = "", decision_id: str | None = None,
                conversation_id: str | None = None):
    from senta.context import ContextManager
    from senta.context.retrieval import default_retriever

    kernel = get_kernel(request)
    ensure_project_tenant(request, kernel.get_project(project_id))
    if conversation_id:
        conversation = kernel.get_conversation(conversation_id)
        ensure_project_tenant(request, kernel.get_project(conversation.project_id))
    gateway = getattr(request.app.state, "gateway", None)
    manager = ContextManager(kernel, retriever=default_retriever(gateway, kernel))
    assembled = manager.assemble(project_id, query=query, decision_id=decision_id,
                                 conversation_id=conversation_id)
    return ok({
        "sections": assembled.sections,
        "manifest": assembled.manifest,
        "total_tokens": assembled.total_tokens,
    }, request)
