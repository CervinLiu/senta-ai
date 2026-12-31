"""存储工厂：按 Profile 选择后端。postgres 为预留，未实现前显式报错。

生产路径规则（D-057）：db_url / object_dir 缺省或为空串时，一律由
storage.data_dir 派生（db = {data_dir}/sda.db，对象 = {data_dir}/objects），
保证 Docker 卷（SDA_DATA_DIR=/data）内数据完整落盘，不依赖进程 CWD。
"""

from __future__ import annotations

from pathlib import Path

from senta.core.errors import ValidationError
from senta.storage.base import StorageAdapter

_DEFAULT_DATA_DIR = "./data"


def _resolve_storage_paths(storage_cfg: dict) -> tuple[str, str]:
    """返回 (db_url, object_dir)：显式配置优先，缺省/空串按 data_dir 派生。"""
    data_dir = storage_cfg.get("data_dir") or _DEFAULT_DATA_DIR
    db_url = storage_cfg.get("db_url") or ""
    if not db_url:
        db_url = f"sqlite:///{Path(data_dir) / 'sda.db'}"
    object_dir = storage_cfg.get("object_dir") or ""
    if not object_dir:
        object_dir = str(Path(data_dir) / "objects")
    return db_url, object_dir


def create_storage(config: dict) -> StorageAdapter:
    storage_cfg = config.get("storage", {})
    backend = storage_cfg.get("backend", "memory")
    if backend == "memory":
        from senta.storage.base import MemoryStorageAdapter

        return MemoryStorageAdapter()
    if backend == "sqlite":
        from senta.storage.sqlite import SqliteStorageAdapter

        db_url, object_dir = _resolve_storage_paths(storage_cfg)
        return SqliteStorageAdapter(db_url=db_url, object_dir=object_dir)
    if backend == "mysql":
        from senta.storage.mysql import MysqlStorageAdapter

        # MySQL 同时保存文档、LONGBLOB 原始对象与 KV；不能回退到本地 object_dir。
        db_url = storage_cfg.get("db_url") or ""
        if not db_url:
            raise ValidationError("mysql 后端需要 storage.db_url")
        return MysqlStorageAdapter(db_url=db_url, pool_size=storage_cfg.get("pool_size", 5))
    if backend == "postgres":
        raise ValidationError("postgres 后端尚未实现（预留）；请使用 sqlite 或 memory")
    raise ValidationError(f"未知存储后端: {backend}")
