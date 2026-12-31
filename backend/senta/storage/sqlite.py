"""SQLite 文档存储与本地对象存储（开发/生产第一实现）。

Schema 由版本化迁移管理（SDA-DEP-002）：SqliteDocuments/SqliteKV 首次打开时
经 MigrationRunner 应用 SDA_MIGRATIONS（幂等；schema_migrations 表记录版本，
回滚见 senta/storage/migrations.py）。
"""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from senta.core.errors import NotFoundError
from senta.storage.base import DocumentRepository, KeyValueStore, ObjectStore, StorageAdapter
from senta.storage.migrations import SDA_MIGRATIONS, MigrationRunner


def _connect(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def _checkpoint(conn: sqlite3.Connection) -> None:
    """写后检查点（D-060）：TRUNCATE 将 WAL 刷回主库并截断。

    保证主库文件始终自洽——文件级备份/恢复/复制（senta ops）都拿到完整状态；
    同时杜绝"最后连接退出时自动检查点把旧 WAL 重刷进主库"的隐患
    （曾致恢复成果被抹掉，见 F-33/F-34）。单写者场景 TRUNCATE 必然成功；
    失败退让 PASSIVE，再失败不阻断写路径（读取仍可走 WAL）。
    """
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.OperationalError:
        try:
            conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        except sqlite3.OperationalError:
            pass


class SqliteDocuments(DocumentRepository):
    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._runner = MigrationRunner(lambda: _connect(self._db_path), SDA_MIGRATIONS)
        self._runner.migrate()
        _checkpoint(self._conn())  # 建表立即落主库：新库文件即自洽

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = _connect(self._db_path)
            self._local.conn = conn
        return conn

    def migration_status(self) -> dict:
        return self._runner.status()

    def close(self) -> None:
        """关闭本线程缓存的连接（停服/恢复前调用；连接按线程缓存，只关当前线程）。"""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def save(self, kind, business_id, project_id, doc):
        internal_id = self._doc_internal_id(doc)
        payload = json.dumps(doc, ensure_ascii=False, default=str)
        conn = self._conn()
        with conn:
            conn.execute(
                """INSERT INTO entities(internal_id, kind, business_id, project_id, doc, created_at, updated_at)
                   VALUES(?,?,?,?,?,?,?)
                   ON CONFLICT(internal_id) DO UPDATE SET
                     kind=excluded.kind, business_id=excluded.business_id,
                     project_id=excluded.project_id, doc=excluded.doc,
                     updated_at=excluded.updated_at""",
                (
                    internal_id, kind, business_id, project_id, payload,
                    doc.get("created_at"), doc.get("updated_at"),
                ),
            )
        _checkpoint(conn)

    def get(self, internal_id):
        with self._conn() as conn:
            row = conn.execute(
                "SELECT doc FROM entities WHERE internal_id=?", (internal_id,)
            ).fetchone()
        if row is None:
            raise NotFoundError(f"实体不存在: {internal_id}")
        return json.loads(row["doc"])

    def get_by_business_id(self, kind, business_id):
        with self._conn() as conn:
            row = conn.execute(
                "SELECT internal_id FROM entities WHERE kind=? AND business_id=?",
                (kind, business_id),
            ).fetchone()
        if row is None:
            raise NotFoundError(f"实体不存在: {kind}/{business_id}")
        return self.get(row["internal_id"])

    def list(self, kind, project_id=None, filters=None, limit=100, offset=0):
        sql = "SELECT doc FROM entities WHERE kind=?"
        params: list[Any] = [kind]
        if project_id is not None:
            sql += " AND project_id=?"
            params.append(project_id)
        for key, value in (filters or {}).items():
            # JSON path 字符串必须完整闭合：'$."key"'（缺右引号会导致 SQL 无法解析）
            sql += f""" AND json_extract(doc, '$."{key}"')=?"""
            params.append(value)
        sql += " ORDER BY created_at LIMIT ? OFFSET ?"
        params.extend([limit, offset])
        with self._conn() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [json.loads(r["doc"]) for r in rows]

    def delete(self, internal_id):
        conn = self._conn()
        with conn:
            cur = conn.execute("DELETE FROM entities WHERE internal_id=?", (internal_id,))
        _checkpoint(conn)
        if cur.rowcount == 0:
            raise NotFoundError(f"实体不存在: {internal_id}")

    def count(self, kind, project_id=None, filters=None):
        sql = "SELECT COUNT(*) AS c FROM entities WHERE kind=?"
        params: list[Any] = [kind]
        if project_id is not None:
            sql += " AND project_id=?"
            params.append(project_id)
        for key, value in (filters or {}).items():
            # 与 list() 保持一致：JSON path 字符串完整闭合
            sql += f""" AND json_extract(doc, '$."{key}"')=?"""
            params.append(value)
        with self._conn() as conn:
            return int(conn.execute(sql, params).fetchone()["c"])


class FileObjectStore(ObjectStore):
    def __init__(self, root: str | Path) -> None:
        self._root = Path(root)
        self._root.mkdir(parents=True, exist_ok=True)

    def _path(self, key: str) -> Path:
        # 防目录穿越
        safe = key.replace("..", "__").lstrip("/")
        return self._root / safe

    def put(self, key, data, content_type="application/octet-stream"):
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key

    def get(self, key):
        path = self._path(key)
        if not path.exists():
            raise NotFoundError(f"对象不存在: {key}")
        return path.read_bytes()

    def exists(self, key):
        return self._path(key).exists()

    def delete(self, key):
        path = self._path(key)
        if path.exists():
            path.unlink()


class SqliteKV(KeyValueStore):
    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._runner = MigrationRunner(lambda: _connect(self._db_path), SDA_MIGRATIONS)
        self._runner.migrate()
        _checkpoint(self._conn())  # 与文档库一致：迁移后主库即自洽

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = _connect(self._db_path)
            self._local.conn = conn
        return conn

    def migration_status(self) -> dict:
        return self._runner.status()

    def close(self) -> None:
        """关闭本线程缓存的连接（停服/恢复前调用；连接按线程缓存，只关当前线程）。"""
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None

    def get(self, key):
        with self._conn() as conn:
            row = conn.execute("SELECT value, expires_at FROM kv_store WHERE key=?", (key,)).fetchone()
        if row is None:
            return None
        import time

        if row["expires_at"] is not None and row["expires_at"] < time.time():
            self.delete(key)
            return None
        return json.loads(row["value"])

    def set(self, key, value, ttl_seconds=None):
        import time

        expires_at = time.time() + ttl_seconds if ttl_seconds else None
        conn = self._conn()
        with conn:
            conn.execute(
                "INSERT INTO kv_store(key, value, expires_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, expires_at=excluded.expires_at",
                (key, json.dumps(value, ensure_ascii=False, default=str), expires_at),
            )
        _checkpoint(conn)

    def delete(self, key):
        conn = self._conn()
        with conn:
            conn.execute("DELETE FROM kv_store WHERE key=?", (key,))
        _checkpoint(conn)


class SqliteStorageAdapter(StorageAdapter):
    def __init__(self, db_url: str, object_dir: str) -> None:
        # db_url 形如 sqlite:///./data/sda.db
        path = db_url.replace("sqlite:///", "", 1)
        self._docs = SqliteDocuments(path)
        self._objects = FileObjectStore(object_dir)
        self._kv = SqliteKV(path)

    def docs(self):
        return self._docs

    def objects(self):
        return self._objects

    def kv(self):
        return self._kv

    def migration_status(self) -> dict:
        return self._docs.migration_status()

    def close(self) -> None:
        """关闭文档库与 KV 连接（实例级恢复前的停服动作）。"""
        self._docs.close()
        self._kv.close()
