"""用户画像 API：五类分层画像项的创建/查询/修改/软删除/恢复/营销授权 + 对话提取（SDA-CONV-003）。

治理语义（与服务层一致）：
- 创建与 PATCH 不得直接开启营销使用授权，必须走专用授权端点（留审计）；
- AI 推测/未知项不得授权营销使用；
- 删除为软删除，可恢复；审计事件保留全部历史。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import ensure_project_tenant, get_kernel, ok, require_api_key
from senta.conversation import ProfileExtractor, ProfileService, default_user_id

router = APIRouter(dependencies=[Depends(require_api_key)])


def get_profile_service(request: Request) -> ProfileService:
    service = getattr(request.app.state, "profile_service", None)
    if service is None:
        service = ProfileService(get_kernel(request))
        request.app.state.profile_service = service
    return service


def _ensure_item_tenant(request: Request, service: ProfileService, item_id: str) -> None:
    """画像项归属链（D-080）：文档级 project_id（_project_of 双写列）→ 租户校验。"""
    project_id = service._project_of(item_id)
    if project_id:
        ensure_project_tenant(request, get_kernel(request).get_project(project_id))


# ================= 项目内画像 =================


@router.post("/projects/{project_id}/profile/items")
def create_profile_item(request: Request, project_id: str, body: dict):
    kernel = get_kernel(request)
    ensure_project_tenant(request, kernel.get_project(project_id))
    service = get_profile_service(request)
    item = service.add_item(
        project_id=project_id,
        user_id=body.get("user_id") or default_user_id(project_id),
        kind=body.get("kind", "explicit_preference"),
        statement=body.get("statement", ""),
        source=body.get("source", "api:user"),
        confidence=float(body.get("confidence", 0.5)),
        editable=bool(body.get("editable", True)),
        # 透传而非静默丢弃：营销授权门禁由服务层统一裁决（置真即 400）
        marketing_use_allowed=bool(body.get("marketing_use_allowed", False)),
        # 页面新增的明确偏好默认视为用户已确认；模型抽取的候选一律未确认
        confirmed=bool(body.get("confirmed", False)),
        actor="user:api",
    )
    return ok(item.to_dict(), request)


@router.get("/projects/{project_id}/profile/items")
def list_profile_items(
    request: Request,
    project_id: str,
    user_id: str = "",
    kind: str = "",
    include_deleted: bool = False,
):
    service = get_profile_service(request)
    ensure_project_tenant(request, get_kernel(request).get_project(project_id))
    items = service.list_items(
        project_id, user_id=user_id or None, kind=kind or None, include_deleted=include_deleted
    )
    return ok({"items": [i.to_dict() for i in items]}, request)


@router.get("/projects/{project_id}/profile")
def profile_summary(request: Request, project_id: str, user_id: str = ""):
    service = get_profile_service(request)
    ensure_project_tenant(request, get_kernel(request).get_project(project_id))
    return ok(service.summarize(project_id, user_id=user_id or None), request)


# ================= 单项操作 =================


@router.get("/profile/items/{item_id}")
def get_profile_item(request: Request, item_id: str):
    service = get_profile_service(request)
    _ensure_item_tenant(request, service, item_id)
    return ok(service.get_item(item_id).to_dict(), request)


@router.patch("/profile/items/{item_id}")
def patch_profile_item(request: Request, item_id: str, body: dict):
    service = get_profile_service(request)
    _ensure_item_tenant(request, service, item_id)
    item = service.update_item(item_id, body, actor="user:api")
    return ok(item.to_dict(), request)


@router.delete("/profile/items/{item_id}")
def delete_profile_item(request: Request, item_id: str):
    service = get_profile_service(request)
    _ensure_item_tenant(request, service, item_id)
    item = service.delete_item(item_id, actor="user:api")
    return ok(item.to_dict(), request)


@router.post("/profile/items/{item_id}/restore")
def restore_profile_item(request: Request, item_id: str):
    service = get_profile_service(request)
    _ensure_item_tenant(request, service, item_id)
    item = service.restore_item(item_id, actor="user:api")
    return ok(item.to_dict(), request)


@router.post("/profile/items/{item_id}/marketing-authorization")
def set_marketing_authorization(request: Request, item_id: str, body: dict):
    if "allowed" not in body:
        from senta.core.errors import ValidationError

        raise ValidationError("缺少 allowed 字段（true=授权 / false=撤销）")
    service = get_profile_service(request)
    _ensure_item_tenant(request, service, item_id)
    item = service.set_marketing_authorization(item_id, bool(body["allowed"]), actor="user:api")
    return ok(item.to_dict(), request)


# ================= 对话提取 =================


@router.post("/conversations/{conversation_id}/profile/extract")
def extract_profile(request: Request, conversation_id: str, body: dict | None = None):
    """按给定文本或最近一条用户消息抽取画像候选（模型优先、规则兜底）。"""
    kernel = get_kernel(request)
    conversation = kernel.get_conversation(conversation_id)  # 存在性校验（404）
    ensure_project_tenant(request, kernel.get_project(conversation.project_id))
    text = (body or {}).get("text", "")
    if not text:
        for message in reversed(kernel.list_messages(conversation_id, limit=200, latest=True)):
            if str(message.role) == "user":
                text = message.content
                break
    if not text:
        from senta.core.errors import ValidationError

        raise ValidationError("未提供文本，且会话中没有用户消息可抽取")

    extractor = ProfileExtractor(gateway=getattr(request.app.state, "gateway", None))
    items, source = extractor.extract(text, use_model=(body or {}).get("use_model", False))
    service = get_profile_service(request)
    created = service.record_extracted(
        project_id=conversation.project_id,
        user_id=default_user_id(conversation.project_id),
        items=items,
        source_prefix=f"conversation:{conversation_id}",
    )
    return ok(
        {
            "created": [i.to_dict() for i in created],
            "source": source,
            "user_id": default_user_id(conversation.project_id),
        },
        request,
    )
