"""用户级隔离：跨用户/跨租户双重拒绝（1.0.17，SDA-ISO-002）。

两层收口，缺一层即裸奔：
1. 存储层 UserScopedRepository——list 注入 user_id 过滤、读写按 user_id
   校验，服务忘记检查也读不到别家数据；
2. API 层 ensure_user_access——动业务前先过闸，与 ensure_project_tenant
   同级，各路由不得自行复制判断逻辑。

403 恒定语义：不泄露资源归属方是谁（details 只给 reason，不给 owner id）。
"""

from __future__ import annotations

from typing import Any

from senta.core.errors import PermissionDeniedError
from senta.isolation.context import RequestContext
from senta.storage.base import DocumentRepository

# 携带 user_id、必须按用户隔离的文档类型（新增用户级实体必须登记进来）
USER_SCOPED_KINDS = frozenset({
    "task_execution",
    "task_workspace",
    "context_snapshot",
    "profile_proposal",
    "user_profile_item",
})


def ensure_user_access(context: RequestContext, entity: Any) -> Any:
    """API 层唯一收口点：实体归属与上下文不一致即拒。

    判据：
    - user_id 强制相等（缺失/不符即拒——这是用户级边界，零通融）；
    - tenant_id 按实体携带情况校验：携带且非空必须相等；
      未携带 tenant 字段的实体（如 UserProfileItem，租户边界由 project_id
      作用域在 D-080 机制承担）跳过租户判据，由 user_id 单独把门。
    """
    user_id = getattr(entity, "user_id", None)
    if user_id != context.user_id:
        raise PermissionDeniedError(
            "资源不属于当前用户",
            details={"reason": "cross_user"},
            message_key="security.cross_user",
        )
    tenant_id = getattr(entity, "tenant_id", None)
    if tenant_id and tenant_id != context.tenant_id:
        raise PermissionDeniedError(
            "资源不属于当前租户",
            details={"reason": "cross_tenant"},
            message_key="security.cross_user",
        )
    return entity


def ensure_doc_user_access(context: RequestContext, doc: dict) -> dict:
    """dict 形态（存储层读回后的文档）的同等校验。"""
    if doc.get("user_id") != context.user_id:
        raise PermissionDeniedError(
            "资源不属于当前用户",
            details={"reason": "cross_user"},
            message_key="security.cross_user",
        )
    tenant_id = doc.get("tenant_id")
    if tenant_id and tenant_id != context.tenant_id:
        raise PermissionDeniedError(
            "资源不属于当前租户",
            details={"reason": "cross_tenant"},
            message_key="security.cross_user",
        )
    return doc


class UserScopedRepository(DocumentRepository):
    """用户级存储包装：在既有 project_id 作用域之下再加一层 user_id 作用域。

    与 D-090 契约一致：不新增 tenant_id 存储参数，user 作用域经
    "登记 kind + doc 内 user_id 字段 + list 过滤注入"实现。
    """

    def __init__(self, inner: DocumentRepository, user_id: str, tenant_id: str = "") -> None:
        self._inner = inner
        self._user_id = user_id
        self._tenant_id = tenant_id

    def _guard_doc(self, kind: str, doc: dict) -> dict:
        if kind not in USER_SCOPED_KINDS:
            return doc
        stored = dict(doc)
        # 写入侧强制归属：调用方塞别人的 user_id 也会被改写成绑定用户
        stored["user_id"] = self._user_id
        if self._tenant_id and "tenant_id" in stored:
            stored["tenant_id"] = self._tenant_id
        return stored

    def _check_read(self, kind: str, doc: dict) -> dict:
        if kind not in USER_SCOPED_KINDS:
            return doc
        if doc.get("user_id") != self._user_id:
            raise PermissionDeniedError(
                "资源不属于当前用户",
                details={"reason": "cross_user"},
                message_key="security.cross_user",
            )
        tenant_id = doc.get("tenant_id")
        if self._tenant_id and tenant_id and tenant_id != self._tenant_id:
            raise PermissionDeniedError(
                "资源不属于当前租户",
                details={"reason": "cross_tenant"},
                message_key="security.cross_user",
            )
        return doc

    def _filter_rows(self, kind: str, rows: list[dict]) -> list[dict]:
        if kind not in USER_SCOPED_KINDS:
            return rows
        out = []
        for row in rows:
            if row.get("user_id") != self._user_id:
                continue
            tenant_id = row.get("tenant_id")
            if self._tenant_id and tenant_id and tenant_id != self._tenant_id:
                continue
            out.append(row)
        return out

    # ---------- DocumentRepository 契约 ----------

    def save(self, kind: str, business_id: str, project_id: str | None, doc: dict) -> None:
        self._inner.save(kind, business_id, project_id, self._guard_doc(kind, doc))

    def get(self, internal_id: str) -> dict:
        doc = self._inner.get(internal_id)
        return self._check_read(doc.get("_kind", ""), doc)

    def get_by_business_id(self, kind: str, business_id: str) -> dict:
        return self._check_read(kind, self._inner.get_by_business_id(kind, business_id))

    def list(
        self,
        kind: str,
        project_id: str | None = None,
        filters: dict | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict]:
        if kind in USER_SCOPED_KINDS:
            # user_id 走存储过滤注入（忘记传也看不到别家数据）；
            # tenant_id 在包装层后过滤（未携带 tenant 字段的文档不被误杀）
            merged = dict(filters or {})
            merged["user_id"] = self._user_id
            rows = self._inner.list(kind, project_id=project_id, filters=merged,
                                    limit=limit, offset=offset)
            return self._filter_rows(kind, rows)
        return self._inner.list(kind, project_id=project_id, filters=filters,
                                limit=limit, offset=offset)

    def delete(self, internal_id: str) -> None:
        doc = self._inner.get(internal_id)
        self._check_read(doc.get("_kind", ""), doc)
        self._inner.delete(internal_id)

    def count(self, kind: str, project_id: str | None = None, filters: dict | None = None) -> int:
        if kind in USER_SCOPED_KINDS:
            merged = dict(filters or {})
            merged["user_id"] = self._user_id
            rows = self._inner.list(kind, project_id=project_id, filters=merged, limit=10**9)
            return len(self._filter_rows(kind, rows))
        return self._inner.count(kind, project_id=project_id, filters=filters)
