"""MySQL 持久化存储适配器（SDA-DATA-001）。

该后端把文档、原始对象和 KV 都保存在 MySQL 的 ``sda_*`` 前缀表中：
- 文档是原生 JSON；
- 原始对象是 LONGBLOB，单件受 20 MiB 上限保护；
- KV 使用 MySQL UTC 时钟判断 TTL。

连接串只在构造时解析为 PyMySQL 连接参数，绝不保存或记录原始 DSN。所有 SQL
值（包括 JSON path）均使用参数绑定；JSON 过滤字段先经过严格的顶层字段名白名单。
"""

from __future__ import annotations

import json
import math
import queue
import re
import secrets
import ssl as ssl_module
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Iterator
from urllib.parse import parse_qs, unquote, urlsplit

from senta.core.errors import NotFoundError
from senta.storage.base import DocumentRepository, KeyValueStore, ObjectStore, StorageAdapter

try:  # 可选依赖：memory/sqlite 部署无需安装 PyMySQL。
    import pymysql
except ImportError:  # pragma: no cover - 依赖缺失路径由工厂/部署环境覆盖
    pymysql = None  # type: ignore[assignment]


MAX_OBJECT_BYTES = 20 * 1024 * 1024
MAX_KEY_BYTES = 767  # utf8mb4 InnoDB 主键在 3072-byte 限制内
# 既有 kernel/audit/导出路径明确传入 10**6；MySQL 后端必须保留该仓储契约。
# 这是调用者请求上限而非静默截断值：实际返回量仍由数据量和 SQL LIMIT 决定。
MAX_LIST_LIMIT = 1_000_000
_MIGRATION_VERSION = 2
_MIGRATIONS = (
    (1, "mysql_documents_objects_kv_schema"),
    (2, "mysql_locks_schema"),
)
_FILTER_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")


class MysqlStorageError(RuntimeError):
    """不带连接串、用户名或数据库主机细节的 MySQL 存储错误。"""


@dataclass(frozen=True)
class _MysqlConnectionConfig:
    """已解析的连接参数；故意不持有原始 DATABASE_URL。"""

    host: str
    port: int
    user: str
    password: str
    database: str
    ssl: dict[str, Any] | None
    connect_timeout: int


def _first(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    return values[0] if values else None


def _positive_int(value: str | None, default: int, *, maximum: int) -> int:
    if value is None or value == "":
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("MySQL 连接超时配置无效") from None
    if not 1 <= number <= maximum:
        raise ValueError("MySQL 连接超时配置超出允许范围")
    return number


def _parse_ssl_options(query: dict[str, list[str]]) -> dict[str, Any] | None:
    """从 DATABASE_URL 查询参数构造 PyMySQL ``ssl`` 字典。

    支持 ``ssl=true|false|required``、``ssl_mode`` 以及 ``ssl_ca``、
    ``ssl_cert``、``ssl_key``、``ssl_verify_cert``、``ssl_verify_identity``。
    文件路径只传给 TLS 库，不会写入日志或错误消息。
    """

    ssl_raw = (_first(query, "ssl") or "").strip()
    inline_ssl_options: dict[str, Any] = {}
    # 部分托管平台用 Node URL 风格 ``ssl={"rejectUnauthorized":true}``。
    # 仅接受该布尔选项，并映射为 PyMySQL/stdlib ssl 的等价安全语义。
    if ssl_raw.startswith("{"):
        try:
            inline_ssl = json.loads(ssl_raw)
        except (TypeError, ValueError):
            raise ValueError("MySQL ssl 参数无效") from None
        if not isinstance(inline_ssl, dict) or set(inline_ssl) - {"rejectUnauthorized"}:
            raise ValueError("MySQL ssl 参数无效")
        reject_unauthorized = inline_ssl.get("rejectUnauthorized", True)
        if not isinstance(reject_unauthorized, bool):
            raise ValueError("MySQL ssl 参数无效")
        if reject_unauthorized:
            # create_default_context 的默认值为 CERT_REQUIRED；显式主机名校验。
            inline_ssl_options.update({
                "check_hostname": True,
                "verify_mode": ssl_module.CERT_REQUIRED,
            })
        else:
            # 仍使用 TLS，但按 URL 配置关闭证书/主机名校验。
            inline_ssl_options.update({"check_hostname": False, "verify_mode": ssl_module.CERT_NONE})
        ssl_value = "true"
    else:
        ssl_value = ssl_raw.lower()
    ssl_mode = (_first(query, "ssl_mode") or "").strip().upper()
    tls_keys = ("ssl_ca", "ssl_cert", "ssl_key", "ssl_verify_cert", "ssl_verify_identity")
    has_tls_options = any(_first(query, key) is not None for key in tls_keys)

    if ssl_value in {"0", "false", "off", "disable", "disabled"} or ssl_mode == "DISABLED":
        if has_tls_options:
            raise ValueError("禁用 TLS 时不能同时提供 TLS 证书参数")
        return None
    if ssl_value and ssl_value not in {"1", "true", "on", "require", "required"}:
        raise ValueError("MySQL ssl 参数无效")
    if ssl_mode and ssl_mode not in {"PREFERRED", "REQUIRED", "VERIFY_CA", "VERIFY_IDENTITY"}:
        raise ValueError("MySQL ssl_mode 参数无效")

    # 有证书选项、显式 ssl=true，或要求校验的 ssl_mode 都开启 TLS。未配置 TLS
    # 参数则保持驱动默认（不意外改变已有内部 MySQL 部署的连通性）。
    enabled = bool(ssl_value or ssl_mode or has_tls_options)
    if not enabled:
        return None

    options: dict[str, Any] = {}
    mapping = {"ssl_ca": "ca", "ssl_cert": "cert", "ssl_key": "key"}
    for source, target in mapping.items():
        value = _first(query, source)
        if value:
            options[target] = value

    verify_cert = (_first(query, "ssl_verify_cert") or "").strip().lower()
    verify_identity = (_first(query, "ssl_verify_identity") or "").strip().lower()
    if ssl_mode in {"VERIFY_CA", "VERIFY_IDENTITY"}:
        options["verify_mode"] = ssl_module.CERT_REQUIRED
        options["check_hostname"] = ssl_mode == "VERIFY_IDENTITY"
    if verify_cert:
        if verify_cert not in {"0", "1", "false", "true", "off", "on"}:
            raise ValueError("MySQL ssl_verify_cert 参数无效")
        if verify_cert in {"1", "true", "on"}:
            options["verify_mode"] = ssl_module.CERT_REQUIRED
            options["check_hostname"] = options.get("check_hostname", False)
        else:
            options["check_hostname"] = False
            options["verify_mode"] = ssl_module.CERT_NONE
    if verify_identity:
        if verify_identity not in {"0", "1", "false", "true", "off", "on"}:
            raise ValueError("MySQL ssl_verify_identity 参数无效")
        if verify_identity in {"1", "true", "on"}:
            options["check_hostname"] = True
    options.update(inline_ssl_options)
    return options


def parse_mysql_url(db_url: str) -> _MysqlConnectionConfig:
    """安全解析 mysql:// 或 mysql+pymysql:// DATABASE_URL，不回显原串。"""

    if not isinstance(db_url, str) or not db_url:
        raise ValueError("MySQL DATABASE_URL 不能为空")
    try:
        parsed = urlsplit(db_url)
    except ValueError:
        raise ValueError("MySQL DATABASE_URL 无效") from None
    if parsed.scheme.lower() not in {"mysql", "mysql+pymysql"}:
        raise ValueError("MySQL DATABASE_URL 必须使用 mysql 协议")
    if not parsed.hostname or parsed.username is None or parsed.path in {"", "/"}:
        raise ValueError("MySQL DATABASE_URL 缺少主机、用户名或数据库名")
    try:
        port = parsed.port or 3306
    except ValueError:
        raise ValueError("MySQL DATABASE_URL 端口无效") from None
    if not 1 <= port <= 65535:
        raise ValueError("MySQL DATABASE_URL 端口无效")

    database = unquote(parsed.path.lstrip("/"))
    if not database or "/" in database or "\x00" in database:
        raise ValueError("MySQL 数据库名无效")
    query = parse_qs(parsed.query, keep_blank_values=True)
    return _MysqlConnectionConfig(
        host=parsed.hostname,
        port=port,
        user=unquote(parsed.username),
        password=unquote(parsed.password or ""),
        database=database,
        ssl=_parse_ssl_options(query),
        connect_timeout=_positive_int(_first(query, "connect_timeout"), 10, maximum=60),
    )


class _MysqlConnectionPool:
    """小型、线程安全的有界 PyMySQL 连接池。

    每一次存储操作独占一个连接，并在完成后归还；异常连接被丢弃而不会继续复用。
    这样既没有线程共享同一连接的问题，也不会在高并发时无限创建连接。
    """

    def __init__(self, connect_kwargs: dict[str, Any], pool_size: int,
                 connect_fn: Callable[..., Any]) -> None:
        if isinstance(pool_size, bool) or not isinstance(pool_size, int) or not 1 <= pool_size <= 32:
            raise ValueError("MySQL 连接池大小必须在 1 到 32 之间")
        self._connect_kwargs = dict(connect_kwargs)
        self._connect_fn = connect_fn
        self._available: queue.LifoQueue[Any] = queue.LifoQueue(maxsize=pool_size)
        self._slots = threading.BoundedSemaphore(pool_size)
        self._closed = False
        self._close_lock = threading.Lock()

    def _connect(self) -> Any:
        try:
            return self._connect_fn(**self._connect_kwargs)
        except Exception:
            raise MysqlStorageError("无法连接 MySQL 存储") from None

    @staticmethod
    def _close_quietly(conn: Any) -> None:
        try:
            conn.close()
        except Exception:
            pass

    @contextmanager
    def connection(self) -> Iterator[Any]:
        with self._close_lock:
            if self._closed:
                raise MysqlStorageError("MySQL 存储已关闭")
        if not self._slots.acquire(timeout=15):
            raise MysqlStorageError("MySQL 连接池繁忙")

        conn: Any | None = None
        reusable = False
        try:
            try:
                conn = self._available.get_nowait()
                try:
                    conn.ping(reconnect=False)
                except Exception:
                    self._close_quietly(conn)
                    conn = None
            except queue.Empty:
                pass
            if conn is None:
                conn = self._connect()
            yield conn
            reusable = True
        finally:
            try:
                if conn is not None:
                    with self._close_lock:
                        closed = self._closed
                    if reusable and not closed:
                        try:
                            self._available.put_nowait(conn)
                        except queue.Full:  # 防御性分支；槽位已保证通常不会发生。
                            self._close_quietly(conn)
                    else:
                        self._close_quietly(conn)
            finally:
                self._slots.release()

    def close(self) -> None:
        with self._close_lock:
            self._closed = True
        while True:
            try:
                self._close_quietly(self._available.get_nowait())
            except queue.Empty:
                return


class _MysqlRuntime:
    """共享的安全游标、事务和幂等 schema 建表逻辑。"""

    def __init__(self, pool: _MysqlConnectionPool) -> None:
        self._pool = pool

    @contextmanager
    def cursor(self, *, write: bool = False) -> Iterator[Any]:
        """交付一个 DictCursor，并在失败时 rollback/丢弃连接，不泄露驱动异常。"""

        try:
            with self._pool.connection() as conn:
                cursor = conn.cursor()
                try:
                    yield cursor
                except Exception:
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    raise
                else:
                    if write:
                        conn.commit()
                    else:
                        # autocommit is off. A SELECT begins a repeatable-read snapshot;
                        # finish it before pooling, otherwise the next request can see
                        # old task states or documents that have already been deleted.
                        conn.rollback()
                finally:
                    try:
                        cursor.close()
                    except Exception:
                        pass
        except (MysqlStorageError, NotFoundError, ValueError):
            raise
        except Exception:
            raise MysqlStorageError("MySQL 存储操作失败") from None

    def migrate(self) -> None:
        """只执行 CREATE ... IF NOT EXISTS / INSERT IGNORE 的加法、幂等迁移。"""

        baseline_statements = (
            """CREATE TABLE IF NOT EXISTS sda_schema_migrations (
                   version INT NOT NULL PRIMARY KEY,
                   name VARCHAR(128) NOT NULL,
                   applied_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
               ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
            """CREATE TABLE IF NOT EXISTS sda_documents (
                   internal_id VARCHAR(255) NOT NULL,
                   kind VARCHAR(128) NOT NULL,
                   business_id VARCHAR(255) NOT NULL,
                   project_id VARCHAR(255) NULL,
                   doc JSON NOT NULL,
                   created_at VARCHAR(255) NULL,
                   updated_at VARCHAR(255) NULL,
                   stored_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                   modified_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                       ON UPDATE CURRENT_TIMESTAMP(6),
                   PRIMARY KEY (internal_id),
                   KEY sda_documents_kind_business (kind, business_id),
                   KEY sda_documents_project_kind (project_id, kind),
                   KEY sda_documents_kind (kind)
               ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
            """CREATE TABLE IF NOT EXISTS sda_objects (
                   object_key VARCHAR(767) NOT NULL,
                   payload LONGBLOB NOT NULL,
                   content_type VARCHAR(255) NOT NULL,
                   created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                   modified_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                       ON UPDATE CURRENT_TIMESTAMP(6),
                   PRIMARY KEY (object_key)
               ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
            """CREATE TABLE IF NOT EXISTS sda_kv (
                   kv_key VARCHAR(767) NOT NULL,
                   value JSON NOT NULL,
                   expires_at DATETIME(6) NULL,
                   created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                   modified_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                       ON UPDATE CURRENT_TIMESTAMP(6),
                   PRIMARY KEY (kv_key),
                   KEY sda_kv_expires_at (expires_at)
               ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
            """CREATE TABLE IF NOT EXISTS sda_quota (
                   quota_key VARCHAR(767) NOT NULL,
                   consumed BIGINT UNSIGNED NOT NULL DEFAULT 0,
                   expires_at DATETIME(6) NOT NULL,
                   created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                   modified_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                       ON UPDATE CURRENT_TIMESTAMP(6),
                   PRIMARY KEY (quota_key),
                   KEY sda_quota_expires_at (expires_at)
               ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
        )
        locks_statement = """CREATE TABLE IF NOT EXISTS sda_locks (
                   lock_key VARCHAR(767) NOT NULL,
                   owner_id VARCHAR(767) NOT NULL,
                   expires_at DATETIME(6) NOT NULL,
                   created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
                   modified_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                       ON UPDATE CURRENT_TIMESTAMP(6),
                   PRIMARY KEY (lock_key),
                   KEY sda_locks_expires_at (expires_at)
               ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4"""
        with self.cursor(write=True) as cur:
            for statement in baseline_statements:
                cur.execute(statement)
            # 保留 v1 记录；已有安装仅会补写 v2，新的安装会留下完整迁移历史。
            cur.execute(
                "INSERT IGNORE INTO sda_schema_migrations(version, name) VALUES (%s, %s)",
                _MIGRATIONS[0],
            )
            # 租约锁单独作为 v2 的纯加法迁移，绝不改写或删除 v1 表/数据。
            cur.execute(locks_statement)
            cur.execute(
                "INSERT IGNORE INTO sda_schema_migrations(version, name) VALUES (%s, %s)",
                _MIGRATIONS[1],
            )

    def migration_status(self) -> dict[str, Any]:
        with self.cursor() as cur:
            cur.execute(
                "SELECT version, name, applied_at FROM sda_schema_migrations ORDER BY version"
            )
            rows = cur.fetchall()
        applied = []
        for row in rows:
            applied_at = row["applied_at"]
            if isinstance(applied_at, datetime):
                applied_at = applied_at.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
            applied.append({"version": int(row["version"]), "name": row["name"], "applied_at": applied_at})
        applied_versions = {entry["version"] for entry in applied}
        expected_versions = [version for version, _ in _MIGRATIONS]
        return {
            "current_version": max(applied_versions) if applied_versions else 0,
            "latest_version": _MIGRATION_VERSION,
            "applied": applied,
            "pending": [version for version in expected_versions if version not in applied_versions],
        }


class _MysqlStoreBase:
    def __init__(self, runtime: _MysqlRuntime) -> None:
        self._runtime = runtime

    @staticmethod
    def _decode_json(value: Any) -> Any:
        if isinstance(value, (dict, list, int, float, bool)) or value is None:
            return value
        if isinstance(value, bytes):
            value = value.decode("utf-8")
        return json.loads(value)

    @staticmethod
    def _encode_json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, default=str, separators=(",", ":"))

    @staticmethod
    def _validate_key(key: str, *, label: str = "键") -> None:
        if not isinstance(key, str) or not key or "\x00" in key or len(key.encode("utf-8")) > MAX_KEY_BYTES:
            raise ValueError(f"{label}不能为空、不能含 NUL 且 UTF-8 长度不得超过 {MAX_KEY_BYTES} 字节")


class MysqlDocuments(_MysqlStoreBase, DocumentRepository):
    """使用 ``sda_documents`` 保存 JSON 文档。"""

    @staticmethod
    def _json_path(key: str) -> str:
        if not isinstance(key, str) or not _FILTER_KEY_RE.fullmatch(key):
            raise ValueError("过滤字段仅允许 ASCII 字母、数字和下划线")
        # key 已验证，路径仍作为 SQL 参数而非 SQL 片段传递。
        return f'$."{key}"'

    @staticmethod
    def _pagination(limit: int, offset: int) -> tuple[int, int]:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= MAX_LIST_LIMIT:
            raise ValueError(f"limit 必须是 0 到 {MAX_LIST_LIMIT} 的整数")
        if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
            raise ValueError("offset 必须是非负整数")
        return limit, offset

    @classmethod
    def _filtered_sql(cls, kind: str, project_id: str | None, filters: dict | None,
                      select: str) -> tuple[str, list[Any]]:
        sql = f"{select} FROM sda_documents WHERE kind=%s"
        params: list[Any] = [kind]
        if project_id is not None:
            sql += " AND project_id=%s"
            params.append(project_id)
        for key, value in (filters or {}).items():
            path = cls._json_path(key)
            # JSON path/value 均为预编译参数，字段名不会进入 SQL 文本。
            sql += " AND JSON_EXTRACT(doc, %s) = CAST(%s AS JSON)"
            params.extend((path, cls._encode_json(value)))
        return sql, params

    def save(self, kind: str, business_id: str, project_id: str | None, doc: dict) -> None:
        internal_id = self._doc_internal_id(doc)
        self._validate_key(internal_id, label="文档 internal_id")
        self._validate_key(kind, label="文档 kind")
        self._validate_key(business_id, label="文档 business_id")
        if project_id is not None:
            self._validate_key(project_id, label="文档 project_id")
        payload = self._encode_json(doc)
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                """INSERT INTO sda_documents
                   (internal_id, kind, business_id, project_id, doc, created_at, updated_at)
                   VALUES (%s, %s, %s, %s, CAST(%s AS JSON), %s, %s)
                   ON DUPLICATE KEY UPDATE
                     kind=VALUES(kind), business_id=VALUES(business_id), project_id=VALUES(project_id),
                     doc=VALUES(doc), created_at=VALUES(created_at), updated_at=VALUES(updated_at),
                     modified_at=CURRENT_TIMESTAMP(6)""",
                (internal_id, kind, business_id, project_id, payload,
                 doc.get("created_at"), doc.get("updated_at")),
            )

    def get(self, internal_id: str) -> dict:
        self._validate_key(internal_id, label="文档 internal_id")
        with self._runtime.cursor() as cur:
            cur.execute("SELECT doc FROM sda_documents WHERE internal_id=%s", (internal_id,))
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(f"实体不存在: {internal_id}")
        return self._decode_json(row["doc"])

    def get_by_business_id(self, kind: str, business_id: str) -> dict:
        self._validate_key(kind, label="文档 kind")
        self._validate_key(business_id, label="文档 business_id")
        with self._runtime.cursor() as cur:
            cur.execute(
                """SELECT doc FROM sda_documents WHERE kind=%s AND business_id=%s
                   ORDER BY modified_at DESC, internal_id ASC LIMIT 1""",
                (kind, business_id),
            )
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(f"实体不存在: {kind}/{business_id}")
        return self._decode_json(row["doc"])

    def list(self, kind: str, project_id: str | None = None, filters: dict | None = None,
             limit: int = 100, offset: int = 0) -> list[dict]:
        self._validate_key(kind, label="文档 kind")
        if project_id is not None:
            self._validate_key(project_id, label="文档 project_id")
        limit, offset = self._pagination(limit, offset)
        sql, params = self._filtered_sql(kind, project_id, filters, "SELECT doc")
        sql += " ORDER BY created_at ASC, internal_id ASC LIMIT %s OFFSET %s"
        params.extend((limit, offset))
        with self._runtime.cursor() as cur:
            cur.execute(sql, tuple(params))
            rows = cur.fetchall()
        return [self._decode_json(row["doc"]) for row in rows]

    def delete(self, internal_id: str) -> None:
        self._validate_key(internal_id, label="文档 internal_id")
        with self._runtime.cursor(write=True) as cur:
            cur.execute("DELETE FROM sda_documents WHERE internal_id=%s", (internal_id,))
            deleted = cur.rowcount
        if deleted == 0:
            raise NotFoundError(f"实体不存在: {internal_id}")

    def count(self, kind: str, project_id: str | None = None, filters: dict | None = None) -> int:
        self._validate_key(kind, label="文档 kind")
        if project_id is not None:
            self._validate_key(project_id, label="文档 project_id")
        sql, params = self._filtered_sql(kind, project_id, filters, "SELECT COUNT(*) AS c")
        with self._runtime.cursor() as cur:
            cur.execute(sql, tuple(params))
            row = cur.fetchone()
        return int(row["c"] if row is not None else 0)


class MysqlObjectStore(_MysqlStoreBase, ObjectStore):
    """MySQL LONGBLOB 对象存储；不写入临时文件系统。"""

    def put(self, key: str, data: bytes, content_type: str = "application/octet-stream") -> str:
        self._validate_key(key, label="对象键")
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise ValueError("对象数据必须为 bytes")
        payload = bytes(data)
        if len(payload) > MAX_OBJECT_BYTES:
            raise ValueError(f"对象大小不得超过 {MAX_OBJECT_BYTES // (1024 * 1024)} MiB")
        if not isinstance(content_type, str) or not content_type or len(content_type) > 255:
            raise ValueError("content_type 必须为不超过 255 字符的非空字符串")
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                """INSERT INTO sda_objects(object_key, payload, content_type) VALUES (%s, %s, %s)
                   ON DUPLICATE KEY UPDATE payload=VALUES(payload), content_type=VALUES(content_type),
                   modified_at=CURRENT_TIMESTAMP(6)""",
                (key, payload, content_type),
            )
        return key

    def get(self, key: str) -> bytes:
        self._validate_key(key, label="对象键")
        with self._runtime.cursor() as cur:
            cur.execute("SELECT payload FROM sda_objects WHERE object_key=%s", (key,))
            row = cur.fetchone()
        if row is None:
            raise NotFoundError(f"对象不存在: {key}")
        return bytes(row["payload"])

    def exists(self, key: str) -> bool:
        self._validate_key(key, label="对象键")
        with self._runtime.cursor() as cur:
            cur.execute("SELECT 1 FROM sda_objects WHERE object_key=%s LIMIT 1", (key,))
            return cur.fetchone() is not None

    def delete(self, key: str) -> None:
        self._validate_key(key, label="对象键")
        with self._runtime.cursor(write=True) as cur:
            cur.execute("DELETE FROM sda_objects WHERE object_key=%s", (key,))


class MysqlKV(_MysqlStoreBase, KeyValueStore):
    """使用 MySQL UTC 时间判断 TTL 的 JSON KV。"""

    def get(self, key: str) -> Any | None:
        self._validate_key(key, label="KV 键")
        with self._runtime.cursor() as cur:
            cur.execute(
                """SELECT value FROM sda_kv WHERE kv_key=%s
                   AND (expires_at IS NULL OR expires_at > UTC_TIMESTAMP(6))""",
                (key,),
            )
            row = cur.fetchone()
        if row is not None:
            return self._decode_json(row["value"])
        # 针对单键的惰性清理；条件删除不会误删并发刷新后的值。
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                """DELETE FROM sda_kv WHERE kv_key=%s AND expires_at IS NOT NULL
                   AND expires_at <= UTC_TIMESTAMP(6)""",
                (key,),
            )
        return None

    def set(self, key: str, value: Any, ttl_seconds: int | float | None = None) -> None:
        self._validate_key(key, label="KV 键")
        expires_at: datetime | None = None
        if ttl_seconds is not None:
            if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)):
                raise ValueError("ttl_seconds 必须是非负秒数或 None")
            if ttl_seconds < 0:
                raise ValueError("ttl_seconds 必须是非负秒数或 None")
            # 以 UTC 保存；读取端以 MySQL UTC_TIMESTAMP(6) 判断，避免应用进程本地时区影响。
            expires_at = datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(seconds=ttl_seconds)
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                """INSERT INTO sda_kv(kv_key, value, expires_at) VALUES (%s, CAST(%s AS JSON), %s)
                   ON DUPLICATE KEY UPDATE value=VALUES(value), expires_at=VALUES(expires_at),
                   modified_at=CURRENT_TIMESTAMP(6)""",
                (key, self._encode_json(value), expires_at),
            )

    def delete(self, key: str) -> None:
        self._validate_key(key, label="KV 键")
        with self._runtime.cursor(write=True) as cur:
            cur.execute("DELETE FROM sda_kv WHERE kv_key=%s", (key,))


class MysqlStorageAdapter(StorageAdapter):
    """SDA MySQL 统一存储门面。

    ``db_url`` 应由受控配置传入，形如 ``mysql://user:password@host:3306/database``。
    MySQL 后端同时承担对象存储，故不接收或使用本地 ``object_dir``。
    """

    def __init__(self, db_url: str, pool_size: int = 5,
                 connect_fn: Callable[..., Any] | None = None) -> None:
        config = parse_mysql_url(db_url)
        if connect_fn is None:
            if pymysql is None:
                raise MysqlStorageError("MySQL 后端需要可选依赖 PyMySQL")
            connect_fn = pymysql.connect
        connect_kwargs: dict[str, Any] = {
            "host": config.host,
            "port": config.port,
            "user": config.user,
            "password": config.password,
            "database": config.database,
            "charset": "utf8mb4",
            "autocommit": False,
            "connect_timeout": config.connect_timeout,
            "read_timeout": 30,
            "write_timeout": 30,
        }
        if pymysql is not None:
            connect_kwargs["cursorclass"] = pymysql.cursors.DictCursor
        if config.ssl is not None:
            connect_kwargs["ssl"] = config.ssl
        self._pool = _MysqlConnectionPool(connect_kwargs, pool_size, connect_fn)
        self._runtime = _MysqlRuntime(self._pool)
        try:
            self._runtime.migrate()
        except Exception:
            self._pool.close()
            raise
        self._docs = MysqlDocuments(self._runtime)
        self._objects = MysqlObjectStore(self._runtime)
        self._kv = MysqlKV(self._runtime)

    def docs(self) -> DocumentRepository:
        return self._docs

    def objects(self) -> ObjectStore:
        return self._objects

    def kv(self) -> KeyValueStore:
        return self._kv

    @staticmethod
    def _lease_ttl_microseconds(ttl_seconds: int | float) -> int:
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)):
            raise ValueError("锁 ttl_seconds 必须是正的有限秒数")
        if isinstance(ttl_seconds, float) and not math.isfinite(ttl_seconds):
            raise ValueError("锁 ttl_seconds 必须是正的有限秒数")
        if ttl_seconds <= 0:
            raise ValueError("锁 ttl_seconds 必须是正的有限秒数")
        try:
            microseconds = int(ttl_seconds * 1_000_000)
        except (OverflowError, ValueError):
            raise ValueError("锁 ttl_seconds 必须是正的有限秒数") from None
        if microseconds <= 0:
            raise ValueError("锁 ttl_seconds 必须至少为一微秒")
        return microseconds

    def get_or_create_secret(self, key: str) -> str:
        """获取一个跨进程稳定的随机秘密，只保存于 ``sda_kv``。

        唯一键的 ``INSERT IGNORE`` 决定获胜实例；无论本实例是否获胜，均在同一事务
        的锁定读取中返回已保存的 JSON 字符串。该方法绝不写入文档仓储，也不在异常
        信息中包含键或秘密值。
        """

        _MysqlStoreBase._validate_key(key, label="秘密键")
        candidate = secrets.token_urlsafe(48)
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                """INSERT IGNORE INTO sda_kv(kv_key, value, expires_at)
                   VALUES (%s, CAST(%s AS JSON), NULL)""",
                (key, _MysqlStoreBase._encode_json(candidate)),
            )
            cur.execute(
                "SELECT value FROM sda_kv WHERE kv_key=%s FOR UPDATE",
                (key,),
            )
            row = cur.fetchone()
            if row is None:
                raise MysqlStorageError("MySQL 持久化秘密读取失败")
            try:
                secret = _MysqlStoreBase._decode_json(row["value"])
            except (TypeError, ValueError, UnicodeDecodeError):
                raise MysqlStorageError("MySQL 持久化秘密读取失败") from None
            if not isinstance(secret, str) or not secret:
                raise MysqlStorageError("MySQL 持久化秘密格式无效")
        return secret

    def acquire_lock(self, key: str, owner: str, ttl_seconds: int | float) -> bool:
        """原子获取或续租一个 MySQL 租约锁。

        先用唯一键 upsert 确保行存在，再以 ``SELECT ... FOR UPDATE`` 串行化同一锁键
        的竞争。锁可由原 owner 续租；其他 owner 仅在 MySQL UTC 时钟确认到期后接管。
        """

        _MysqlStoreBase._validate_key(key, label="锁键")
        _MysqlStoreBase._validate_key(owner, label="锁 owner")
        ttl_microseconds = self._lease_ttl_microseconds(ttl_seconds)
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                """INSERT INTO sda_locks(lock_key, owner_id, expires_at)
                   VALUES (%s, %s, DATE_ADD(UTC_TIMESTAMP(6), INTERVAL %s MICROSECOND))
                   ON DUPLICATE KEY UPDATE lock_key=VALUES(lock_key)""",
                (key, owner, ttl_microseconds),
            )
            cur.execute(
                """SELECT owner_id, expires_at,
                          expires_at <= UTC_TIMESTAMP(6) AS expired
                   FROM sda_locks WHERE lock_key=%s FOR UPDATE""",
                (key,),
            )
            row = cur.fetchone()
            if row is None:
                raise MysqlStorageError("MySQL 租约锁读取失败")
            if row["owner_id"] == owner:
                cur.execute(
                    """UPDATE sda_locks
                       SET expires_at=DATE_ADD(UTC_TIMESTAMP(6), INTERVAL %s MICROSECOND)
                       WHERE lock_key=%s""",
                    (ttl_microseconds, key),
                )
                return True
            if bool(row["expired"]):
                cur.execute(
                    """UPDATE sda_locks
                       SET owner_id=%s,
                           expires_at=DATE_ADD(UTC_TIMESTAMP(6), INTERVAL %s MICROSECOND)
                       WHERE lock_key=%s""",
                    (owner, ttl_microseconds, key),
                )
                return True
        return False

    def release_lock(self, key: str, owner: str) -> bool:
        """仅在 ``owner`` 仍匹配时释放锁；未知锁和非 owner 均返回 ``False``。"""

        _MysqlStoreBase._validate_key(key, label="锁键")
        _MysqlStoreBase._validate_key(owner, label="锁 owner")
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                "DELETE FROM sda_locks WHERE lock_key=%s AND owner_id=%s",
                (key, owner),
            )
            return cur.rowcount == 1

    def advance_token_family(self, family: str, expected_gen: int) -> str:
        """原子推进 refresh-token family 代际，或以 fail-closed 方式标记重放。

        返回 ``advanced``、``replayed``、``revoked`` 或 ``missing``。族文档及其内容
        从不返回给调用者：调用者只能据此决定签发、拒绝或作废会话。
        """

        _MysqlStoreBase._validate_key(family, label="令牌 family")
        if isinstance(expected_gen, bool) or not isinstance(expected_gen, int) or expected_gen < 0:
            raise ValueError("令牌 expected_gen 必须是非负整数")
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                """SELECT internal_id, doc FROM sda_documents
                   WHERE kind=%s AND business_id=%s
                   ORDER BY modified_at DESC, internal_id ASC LIMIT 1 FOR UPDATE""",
                ("token_family", family),
            )
            row = cur.fetchone()
            if row is None:
                return "missing"
            try:
                state = _MysqlStoreBase._decode_json(row["doc"])
            except (TypeError, ValueError, UnicodeDecodeError):
                raise MysqlStorageError("MySQL 令牌家庭状态无效") from None
            if not isinstance(state, dict):
                raise MysqlStorageError("MySQL 令牌家庭状态无效")
            if state.get("revoked"):
                return "revoked"
            generation = state.get("gen")
            if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
                raise MysqlStorageError("MySQL 令牌家庭状态无效")
            if expected_gen == generation:
                state["gen"] = generation + 1
                result = "advanced"
            elif expected_gen < generation:
                # 同一 refresh 代再次出现表示重放；族级撤销会同步使 access 失效。
                state["revoked"] = True
                result = "replayed"
            else:
                # 已签发令牌不应领先持久化代际。为避免状态回退后的异常令牌被放行，
                # 以 fail-closed 方式撤销该族，但不把文档内容暴露给调用者。
                state["revoked"] = True
                result = "revoked"
            cur.execute(
                """UPDATE sda_documents
                   SET doc=CAST(%s AS JSON), modified_at=CURRENT_TIMESTAMP(6)
                   WHERE internal_id=%s""",
                (_MysqlStoreBase._encode_json(state), row["internal_id"]),
            )
            return result

    def consume_quota(self, key: str, amount: int, limit: int,
                      ttl_seconds: int | float) -> bool:
        """原子预留一个有 TTL 的配额，未超过 ``limit`` 时返回 ``True``。

        这是 MySQL 专用的可选辅助能力，不扩展 ``StorageAdapter`` 抽象。它适用于
        匿名客户的日请求计数或全局月度保守费用预留。实现先执行无副作用的 upsert
        取得（或创建）键行，再 ``SELECT ... FOR UPDATE``：并发调用会串行化；仅
        成功预留会更新 consumed 和从当前 UTC 时间重新计算 TTL。返回值不暴露余额。
        """

        _MysqlStoreBase._validate_key(key, label="配额键")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount <= 0:
            raise ValueError("配额 amount 必须是正整数")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError("配额 limit 必须是非负整数")
        if isinstance(ttl_seconds, bool) or not isinstance(ttl_seconds, (int, float)):
            raise ValueError("配额 ttl_seconds 必须是正秒数")
        if ttl_seconds <= 0:
            raise ValueError("配额 ttl_seconds 必须是正秒数")
        # 明知单次申请已经超限时不创建无用行，也不刷新已有 TTL。
        if amount > limit:
            return False

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        next_expiry = now + timedelta(seconds=ttl_seconds)
        with self._runtime.cursor(write=True) as cur:
            # ON DUPLICATE KEY 的 no-op 更新会等待并锁住已存在的唯一键；插入成功后
            # 也在本事务中保有该行锁，随后 locking read 可安全读取当前 consumed。
            cur.execute(
                """INSERT INTO sda_quota(quota_key, consumed, expires_at) VALUES (%s, 0, %s)
                   ON DUPLICATE KEY UPDATE quota_key=VALUES(quota_key)""",
                (key, next_expiry),
            )
            cur.execute(
                "SELECT consumed, expires_at FROM sda_quota WHERE quota_key=%s FOR UPDATE",
                (key,),
            )
            row = cur.fetchone()
            # upsert 成功后该行必然存在；防御性失败也不返回可能误导调用方的余额。
            if row is None:
                raise MysqlStorageError("MySQL 配额预留失败")
            expires_at = row["expires_at"]
            if isinstance(expires_at, datetime) and expires_at.tzinfo is not None:
                expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)
            consumed = 0 if expires_at <= now else int(row["consumed"])
            # 写成减法比较，避免额外大整数加法的边界问题。
            if amount > limit - consumed:
                return False
            cur.execute(
                """UPDATE sda_quota SET consumed=%s, expires_at=%s
                   WHERE quota_key=%s""",
                (consumed + amount, next_expiry, key),
            )
        return True

    def settle_quota(self, key: str, ticket: str, reserved: int, charged: int) -> None:
        """2.0.1：同一预留只结算一次，成功只保留费用，明确拒收收费为零。"""
        _MysqlStoreBase._validate_key(key, label="配额键")
        if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in (reserved, charged)):
            raise ValueError("预留和结算必须为非负整数")
        marker = "quota-settled:" + ticket
        _MysqlStoreBase._validate_key(marker, label="结算标记")
        with self._runtime.cursor(write=True) as cur:
            cur.execute(
                "INSERT IGNORE INTO sda_kv(kv_key, value, expires_at) VALUES (%s, CAST(%s AS JSON), %s)",
                (marker, "true", datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=45)),
            )
            if cur.rowcount == 0:
                return
            cur.execute(
                "UPDATE sda_quota SET consumed=GREATEST(0, consumed + %s) WHERE quota_key=%s",
                (charged - reserved, key),
            )

    def migration_status(self) -> dict[str, Any]:
        return self._runtime.migration_status()

    def close(self) -> None:
        self._pool.close()
