"""存储抽象：关系/文档/对象/向量全部经 Adapter 访问（SDA-DATA-001）。

第一实现：内存（测试）与 SQLite（开发/生产）；代码不直接依赖具体后端。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, Iterable

from senta.core.errors import NotFoundError


class DocumentRepository(ABC):
    """通用文档仓储：按 internal_id / business_id / project_id 存取 JSON 文档。"""

    @staticmethod
    def _doc_internal_id(doc: dict) -> str:
        # 统一取内部 ID：实体用 internal_id，事件/快照等用各自主键回退
        for key in ("internal_id", "event_id", "snapshot_id", "backup_id", "index_id"):
            if doc.get(key):
                return doc[key]
        raise ValueError("文档缺少 internal_id/event_id/snapshot_id")

    @abstractmethod
    def save(self, kind: str, business_id: str, project_id: str | None, doc: dict) -> None: ...

    @abstractmethod
    def get(self, internal_id: str) -> dict: ...

    @abstractmethod
    def get_by_business_id(self, kind: str, business_id: str) -> dict: ...

    @abstractmethod
    def list(
        self,
        kind: str,
        project_id: str | None = None,
        filters: dict | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict]: ...

    @abstractmethod
    def delete(self, internal_id: str) -> None: ...

    @abstractmethod
    def count(self, kind: str, project_id: str | None = None, filters: dict | None = None) -> int: ...


class ObjectStore(ABC):
    """原始文件/图片/音频对象存储。原始数据绝不因摘要删除。"""

    @abstractmethod
    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str: ...

    @abstractmethod
    def get(self, key: str) -> bytes: ...

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...


class KeyValueStore(ABC):
    """缓存/向量索引等可失效存储。"""

    @abstractmethod
    def get(self, key: str) -> Any | None: ...

    @abstractmethod
    def set(self, key: str, value: Any, ttl_seconds: int | None = None) -> None: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...


class StorageAdapter(ABC):
    """统一存储门面。"""

    @abstractmethod
    def docs(self) -> DocumentRepository: ...

    @abstractmethod
    def objects(self) -> ObjectStore: ...

    @abstractmethod
    def kv(self) -> KeyValueStore: ...

    def close(self) -> None:  # pragma: no cover - 默认无操作
        pass


class InMemoryDocuments(DocumentRepository):
    def __init__(self) -> None:
        self._by_internal: dict[str, dict] = {}
        self._by_business: dict[tuple[str, str], str] = {}  # (kind, business_id) -> internal_id

    def save(self, kind, business_id, project_id, doc):
        internal_id = self._doc_internal_id(doc)
        stored = dict(doc)
        stored["_kind"] = kind
        stored["_business_id"] = business_id
        stored["_project_id"] = project_id
        self._by_internal[internal_id] = stored
        self._by_business[(kind, business_id)] = internal_id

    def get(self, internal_id):
        doc = self._by_internal.get(internal_id)
        if doc is None:
            raise NotFoundError(f"实体不存在: {internal_id}")
        return {k: v for k, v in doc.items() if not k.startswith("_")}

    def get_by_business_id(self, kind, business_id):
        internal_id = self._by_business.get((kind, business_id))
        if internal_id is None:
            raise NotFoundError(f"实体不存在: {kind}/{business_id}")
        return self.get(internal_id)

    def list(self, kind, project_id=None, filters=None, limit=100, offset=0):
        rows = [d for d in self._by_internal.values() if d.get("_kind") == kind]
        if project_id is not None:
            rows = [d for d in rows if d.get("_project_id") == project_id]
        for key, value in (filters or {}).items():
            rows = [d for d in rows if d.get(key) == value]
        rows.sort(key=lambda d: d.get("created_at", ""))
        sliced = rows[offset : offset + limit]
        return [{k: v for k, v in d.items() if not k.startswith("_")} for d in sliced]

    def delete(self, internal_id):
        doc = self._by_internal.pop(internal_id, None)
        if doc is None:
            raise NotFoundError(f"实体不存在: {internal_id}")
        self._by_business.pop((doc.get("_kind"), doc.get("_business_id")), None)

    def count(self, kind, project_id=None, filters=None):
        return len(self.list(kind, project_id=project_id, filters=filters, limit=10**9))


class InMemoryObjects(ObjectStore):
    def __init__(self) -> None:
        self._data: dict[str, tuple[bytes, str]] = {}

    def put(self, key, data, content_type="application/octet-stream"):
        self._data[key] = (data, content_type)
        return key

    def get(self, key):
        if key not in self._data:
            raise NotFoundError(f"对象不存在: {key}")
        return self._data[key][0]

    def exists(self, key):
        return key in self._data

    def delete(self, key):
        self._data.pop(key, None)


class InMemoryKV(KeyValueStore):
    def __init__(self) -> None:
        self._data: dict[str, Any] = {}

    def get(self, key):
        return self._data.get(key)

    def set(self, key, value, ttl_seconds=None):
        self._data[key] = value

    def delete(self, key):
        self._data.pop(key, None)


class MemoryStorageAdapter(StorageAdapter):
    def __init__(self) -> None:
        self._docs = InMemoryDocuments()
        self._objects = InMemoryObjects()
        self._kv = InMemoryKV()

    def docs(self):
        return self._docs

    def objects(self):
        return self._objects

    def kv(self):
        return self._kv
