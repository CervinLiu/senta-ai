"""MySQL SDA 存储契约测试。

默认只运行无网络的录制连接测试。若执行环境显式注入 DATABASE_URL，真实库测试只
创建带随机 kind / business_id 的记录，并在 finally 中逐一删除；测试从不打印 DSN。
"""

from __future__ import annotations

import json
import os
import ssl
import uuid
import warnings
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from senta.core.errors import NotFoundError, ValidationError
from senta.storage.factory import create_storage
from senta.storage.mysql import MAX_LIST_LIMIT, MAX_OBJECT_BYTES, MysqlStorageAdapter, parse_mysql_url


class _RecordingCursor:
    def __init__(self, conn: "_RecordingConnection") -> None:
        self._conn = conn
        self.rowcount = 1
        self._one: dict[str, Any] | None = None
        self._all: list[dict[str, Any]] = []

    def execute(self, sql: str, params: Any = None) -> int:
        self._conn.executed.append((sql, params))
        normalized = " ".join(sql.split()).lower()
        self._one = None
        self._all = []
        if normalized.startswith("insert ignore into sda_schema_migrations"):
            version, name = params
            self._conn.migrations[int(version)] = name
        elif "from sda_schema_migrations" in normalized:
            self._all = [
                {"version": version, "name": name,
                 "applied_at": datetime(2026, 1, 1, tzinfo=timezone.utc)}
                for version, name in sorted(self._conn.migrations.items())
            ]
        elif "select internal_id, doc from sda_documents" in normalized:
            family = params[1]
            row = self._conn.token_families.get(family)
            if row is not None:
                self._one = {"internal_id": row["internal_id"], "doc": json.dumps(row["doc"])}
        elif normalized.startswith("update sda_documents set doc=cast"):
            doc_json, internal_id = params
            for row in self._conn.token_families.values():
                if row["internal_id"] == internal_id:
                    row["doc"] = json.loads(doc_json)
                    break
        elif "select doc from sda_documents where internal_id" in normalized:
            self._one = {"doc": self._conn.document_json}
        elif "select doc from sda_documents where kind=" in normalized:
            if "business_id=" in normalized:
                self._one = {"doc": self._conn.document_json}
            else:
                self._all = [{"doc": self._conn.document_json}]
        elif "select count(*) as c from sda_documents" in normalized:
            self._one = {"c": 1}
        elif "select payload from sda_objects" in normalized:
            self._one = {"payload": b"raw-evidence"}
        elif "select 1 from sda_objects" in normalized:
            self._one = {"one": 1}
        elif normalized.startswith("insert ignore into sda_kv"):
            key, value_json = params
            self._conn.secret_values.setdefault(key, value_json)
        elif "select value from sda_kv where kv_key=%s for update" in normalized:
            value_json = self._conn.secret_values.get(params[0])
            if value_json is not None:
                self._one = {"value": value_json}
        elif "select value from sda_kv" in normalized:
            self._one = {"value": json.dumps({"answer": 42})}
        elif normalized.startswith("insert into sda_locks"):
            key, owner, ttl_microseconds = params
            self._conn.locks.setdefault(key, {
                "owner_id": owner,
                "expires_at": self._conn.db_now + timedelta(microseconds=ttl_microseconds),
            })
        elif "from sda_locks where lock_key=%s for update" in normalized:
            lock = self._conn.locks.get(params[0])
            if lock is not None:
                self._one = {
                    **lock,
                    "expired": lock["expires_at"] <= self._conn.db_now,
                }
        elif normalized.startswith("update sda_locks set expires_at"):
            ttl_microseconds, key = params
            self._conn.locks[key]["expires_at"] = (
                self._conn.db_now + timedelta(microseconds=ttl_microseconds)
            )
        elif normalized.startswith("update sda_locks set owner_id"):
            owner, ttl_microseconds, key = params
            self._conn.locks[key] = {
                "owner_id": owner,
                "expires_at": self._conn.db_now + timedelta(microseconds=ttl_microseconds),
            }
        elif normalized.startswith("delete from sda_locks"):
            key, owner = params
            if self._conn.locks.get(key, {}).get("owner_id") == owner:
                del self._conn.locks[key]
                self.rowcount = 1
            else:
                self.rowcount = 0
        elif normalized.startswith("insert into sda_quota"):
            self._conn.quota_exists = True
        elif "select consumed, expires_at from sda_quota" in normalized:
            if self._conn.quota_exists:
                self._one = {"consumed": self._conn.quota_consumed,
                             "expires_at": self._conn.quota_expires_at}
        elif normalized.startswith("update sda_quota set consumed"):
            self._conn.quota_consumed = params[0]
            self._conn.quota_expires_at = params[1]
        return 1

    def fetchone(self) -> dict[str, Any] | None:
        return self._one

    def fetchall(self) -> list[dict[str, Any]]:
        return self._all

    def close(self) -> None:
        return None


class _RecordingConnection:
    def __init__(self) -> None:
        self.executed: list[tuple[str, Any]] = []
        self.document_json = json.dumps({"internal_id": "doc-1", "state": "ready"})
        self.migrations: dict[int, str] = {}
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.secret_values: dict[str, str] = {}
        self.db_now = datetime(2026, 10, 27, 12, 0, 0)
        self.locks: dict[str, dict[str, Any]] = {}
        self.token_families: dict[str, dict[str, Any]] = {}
        self.quota_exists = False
        self.quota_consumed = 0
        self.quota_expires_at = datetime(2099, 1, 1)

    def cursor(self) -> _RecordingCursor:
        return _RecordingCursor(self)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def ping(self, reconnect: bool = False) -> None:
        if self.closed:
            raise RuntimeError("closed")

    def close(self) -> None:
        self.closed = True


class _RecordingConnect:
    def __init__(self) -> None:
        self.conn = _RecordingConnection()
        self.kwargs: dict[str, Any] = {}

    def __call__(self, **kwargs: Any) -> _RecordingConnection:
        self.kwargs = kwargs
        return self.conn


def _adapter() -> tuple[MysqlStorageAdapter, _RecordingConnect]:
    connector = _RecordingConnect()
    adapter = MysqlStorageAdapter(
        "mysql://unit:password@mysql.invalid:3307/sda_unit?ssl=true&connect_timeout=5",
        pool_size=1,
        connect_fn=connector,
    )
    return adapter, connector


def test_mysql_read_transaction_finishes_before_connection_is_reused():
    adapter, connector = _adapter()
    try:
        before = connector.conn.rollbacks
        adapter.docs().get_by_business_id("test", "doc-1")
        assert connector.conn.rollbacks == before + 1
        adapter.docs().get_by_business_id("test", "doc-1")
        assert connector.conn.rollbacks == before + 2
    finally:
        adapter.close()


def test_mysql_url_parses_tls_without_retaining_or_exposing_raw_dsn():
    config = parse_mysql_url(
        "mysql+pymysql://unit:password@db.example:3307/sda_unit?ssl=true&ssl_ca=%2Fca.pem"
    )
    assert (config.host, config.port, config.database, config.connect_timeout) == (
        "db.example", 3307, "sda_unit", 10
    )
    assert config.ssl == {"ca": "/ca.pem"}
    platform_tls = parse_mysql_url(
        "mysql://unit:password@db.example/sda_unit?ssl=%7B%22rejectUnauthorized%22%3Atrue%7D"
    )
    assert platform_tls.ssl is not None
    assert platform_tls.ssl["check_hostname"] is True
    assert platform_tls.ssl["verify_mode"] == ssl.CERT_REQUIRED


def test_mysql_storage_contract_with_recording_connection():
    adapter, connector = _adapter()
    docs = adapter.docs()
    objects = adapter.objects()
    kv = adapter.kv()
    document = {"internal_id": "doc-1", "state": "ready", "created_at": "2026-01-01T00:00:00Z"}

    # DocumentRepository: save/get/get_by_business_id/list/delete/count
    docs.save("unit_kind", "business-1", "project-1", document)
    assert docs.get("doc-1") == {"internal_id": "doc-1", "state": "ready"}
    assert docs.get_by_business_id("unit_kind", "business-1") == {
        "internal_id": "doc-1", "state": "ready"
    }
    assert docs.list("unit_kind", "project-1", {"state": "ready"}) == [
        {"internal_id": "doc-1", "state": "ready"}
    ]
    assert docs.count("unit_kind", "project-1", {"state": "ready"}) == 1
    docs.delete("doc-1")

    # 与内存/SQLite 原有契约一致：10**6 必须被精确绑定到 LIMIT，而非拒绝或静默截断。
    assert MAX_LIST_LIMIT == 10**6
    assert docs.list("unit_kind", limit=10**6) == [{"internal_id": "doc-1", "state": "ready"}]
    large_limit_sql, large_limit_params = next(
        (sql, params) for sql, params in reversed(connector.conn.executed)
        if "FROM sda_documents" in sql and "LIMIT %s OFFSET %s" in sql
    )
    assert large_limit_sql
    assert large_limit_params[-2:] == (10**6, 0)
    before_over_limit = len(connector.conn.executed)
    with pytest.raises(ValueError, match="1000000"):
        docs.list("unit_kind", limit=10**6 + 1)
    assert len(connector.conn.executed) == before_over_limit

    # ObjectStore: put/get/exists/delete；限制先于任何 DB 操作。
    assert objects.put("unit/raw", b"raw-evidence", "application/octet-stream") == "unit/raw"
    assert objects.get("unit/raw") == b"raw-evidence"
    assert objects.exists("unit/raw") is True
    objects.delete("unit/raw")
    before = len(connector.conn.executed)
    with pytest.raises(ValueError, match="20 MiB"):
        objects.put("unit/too-large", b"x" * (MAX_OBJECT_BYTES + 1))
    assert len(connector.conn.executed) == before

    # KeyValueStore: JSON 往返、0 秒 TTL 作为立即到期的明确写入、删除。
    kv.set("unit/kv", {"answer": 42}, ttl_seconds=0)
    assert kv.get("unit/kv") == {"answer": 42}
    kv.delete("unit/kv")

    # 可选配额辅助：先 upsert 键行，再 SELECT ... FOR UPDATE，第二次超限不累加。
    assert adapter.consume_quota("unit/quota", amount=3, limit=5, ttl_seconds=60) is True
    assert adapter.consume_quota("unit/quota", amount=3, limit=5, ttl_seconds=60) is False
    assert connector.conn.quota_consumed == 3

    status = adapter.migration_status()
    assert status["current_version"] == 2
    assert status["pending"] == []
    assert connector.kwargs["ssl"] == {}
    assert connector.kwargs["host"] == "mysql.invalid"
    assert connector.conn.commits >= 1

    executed = connector.conn.executed
    filtered = [entry for entry in executed if "JSON_EXTRACT(doc, %s)" in entry[0]]
    assert filtered
    assert all('$."state"' in entry[1] for entry in filtered)
    quota_locking_reads = [sql for sql, _ in executed if "FOR UPDATE" in sql and "sda_quota" in sql]
    assert quota_locking_reads
    before_invalid_path = len(executed)
    with pytest.raises(ValueError, match="过滤字段"):
        docs.list("unit_kind", filters={'state"); DROP TABLE sda_documents; --': "ready"})
    assert len(executed) == before_invalid_path
    assert all("DROP TABLE sda_documents" not in sql for sql, _ in executed)

    adapter.close()


def test_mysql_hardening_helpers_use_parameterized_locking_transactions():
    """录制连接只验证 SQL/参数和状态机，不伪称为真实 MySQL 并发测试。"""

    # 已有 v1 安装只会补建 v2 锁表并登记 v2；不会要求重建旧表或删除旧迁移记录。
    upgraded_connector = _RecordingConnect()
    upgraded_connector.conn.migrations[1] = "mysql_documents_objects_kv_schema"
    upgraded = MysqlStorageAdapter(
        "mysql://unit:password@mysql.invalid:3307/sda_unit?ssl=true&connect_timeout=5",
        pool_size=1,
        connect_fn=upgraded_connector,
    )
    assert upgraded.migration_status()["pending"] == []
    assert upgraded_connector.conn.migrations == {
        1: "mysql_documents_objects_kv_schema", 2: "mysql_locks_schema",
    }
    assert any("CREATE TABLE IF NOT EXISTS sda_locks" in sql
               for sql, _ in upgraded_connector.conn.executed)
    upgraded.close()

    adapter, connector = _adapter()
    conn = connector.conn

    # 同一键第二次读取的是 INSERT IGNORE 首次获胜者；断言只比较哈希，失败输出不会泄露秘密。
    secret = adapter.get_or_create_secret("unit/signing-secret")
    assert isinstance(secret, str)
    assert len(secret) >= 64
    assert hash(adapter.get_or_create_secret("unit/signing-secret")) == hash(secret)
    assert set(conn.secret_values) == {"unit/signing-secret"}
    secret_sql = [sql for sql, _ in conn.executed if "sda_kv" in sql]
    assert any("INSERT IGNORE INTO sda_kv" in sql for sql in secret_sql)
    assert any("FOR UPDATE" in sql for sql in secret_sql)
    assert all("sda_documents" not in sql for sql in secret_sql)

    # owner 可续租；另一 owner 在到期前不能抢占，也不能释放；到期后可以接管。
    assert adapter.acquire_lock("unit/conversation-lock", "worker-a", ttl_seconds=60) is True
    assert adapter.acquire_lock("unit/conversation-lock", "worker-a", ttl_seconds=60) is True
    assert adapter.acquire_lock("unit/conversation-lock", "worker-b", ttl_seconds=60) is False
    assert adapter.release_lock("unit/conversation-lock", "worker-b") is False
    conn.locks["unit/conversation-lock"]["expires_at"] = conn.db_now - timedelta(microseconds=1)
    assert adapter.acquire_lock("unit/conversation-lock", "worker-b", ttl_seconds=60) is True
    assert conn.locks["unit/conversation-lock"]["owner_id"] == "worker-b"
    assert adapter.release_lock("unit/conversation-lock", "worker-b") is True
    assert adapter.release_lock("unit/conversation-lock", "worker-b") is False
    with pytest.raises(ValueError, match="ttl_seconds"):
        adapter.acquire_lock("unit/conversation-lock", "worker-a", ttl_seconds=0)

    # 同代的第二次刷新会原子撤销家庭；返回值不包含族文档。
    family = "family-recorded"
    conn.token_families[family] = {
        "internal_id": "int-tf-family-recorded",
        "doc": {"internal_id": "int-tf-family-recorded", "fam": family, "gen": 7, "revoked": False},
    }
    assert adapter.advance_token_family("missing-family", 0) == "missing"
    assert adapter.advance_token_family(family, 7) == "advanced"
    assert conn.token_families[family]["doc"]["gen"] == 8
    assert adapter.advance_token_family(family, 7) == "replayed"
    assert conn.token_families[family]["doc"]["revoked"] is True
    assert adapter.advance_token_family(family, 8) == "revoked"
    future_family = "future-family-recorded"
    conn.token_families[future_family] = {
        "internal_id": "int-tf-future-family-recorded",
        "doc": {"internal_id": "int-tf-future-family-recorded", "fam": future_family,
                "gen": 3, "revoked": False},
    }
    assert adapter.advance_token_family(future_family, 4) == "revoked"
    assert conn.token_families[future_family]["doc"] == {
        "internal_id": "int-tf-future-family-recorded", "fam": future_family,
        "gen": 3, "revoked": True,
    }
    with pytest.raises(ValueError, match="expected_gen"):
        adapter.advance_token_family(family, -1)

    executed = conn.executed
    lock_upserts = [sql for sql, _ in executed if "INSERT INTO sda_locks" in sql]
    lock_reads = [sql for sql, _ in executed if "FROM sda_locks" in sql and "FOR UPDATE" in sql]
    lock_operations = [
        sql for sql, _ in executed
        if "sda_locks" in sql and not sql.lstrip().startswith("CREATE TABLE")
    ]
    family_reads = [
        sql for sql, params in executed
        if "FROM sda_documents" in sql and "FOR UPDATE" in sql and params == ("token_family", family)
    ]
    assert lock_upserts and all("ON DUPLICATE KEY UPDATE lock_key=VALUES(lock_key)" in sql for sql in lock_upserts)
    assert lock_reads
    assert all("%s" in sql for sql in lock_operations)
    assert family_reads
    assert any("UPDATE sda_documents" in sql and "CAST(%s AS JSON)" in sql for sql, _ in executed)

    adapter.close()


def test_mysql_storage_not_found_and_factory_compatible_close():
    adapter, _ = _adapter()
    # 录制连接中所有 get 查询返回一条记录；用删除后的关闭行为验证异常不泄出连接串。
    adapter.close()
    with pytest.raises(Exception) as exc:
        adapter.docs().get("missing")
    assert "mysql://" not in str(exc.value)


def test_mysql_factory_selects_optional_backend_without_local_object_directory(monkeypatch):
    adapter, _ = _adapter()
    import senta.storage.mysql as mysql_module

    monkeypatch.setattr(mysql_module, "MysqlStorageAdapter", lambda **kwargs: adapter)
    selected = create_storage({"storage": {
        "backend": "mysql", "db_url": "mysql://unit:password@mysql.invalid/sda_unit", "pool_size": 1,
    }})
    assert selected is adapter
    adapter.close()
    with pytest.raises(ValidationError, match="storage.db_url"):
        create_storage({"storage": {"backend": "mysql"}})


with warnings.catch_warnings():
    # 该受限变更不能编辑全局 pytest 配置；保留 -m actual 可选标记而不污染默认输出。
    warnings.simplefilter("ignore", pytest.PytestUnknownMarkWarning)
    _actual = pytest.mark.actual


@_actual
def test_mysql_real_roundtrip_when_database_url_is_injected():
    """受显式开关保护的最小真实 MySQL 验证；从不展示连接串或秘密。"""

    if os.environ.get("RUN_MYSQL_TESTS") != "1":
        pytest.skip("仅在 RUN_MYSQL_TESTS=1 时运行真实 MySQL 契约测试")
    db_url = os.environ.get("DATABASE_URL")
    if not db_url:
        pytest.skip("DATABASE_URL 未注入，跳过真实 MySQL 契约测试")

    token = uuid.uuid4().hex
    kind = f"sda_mysql_test_{token[:16]}"
    project_id = f"project_{token[:20]}"
    other_project_id = f"project_other_{token[:14]}"
    business_id = f"business_{token}"
    other_business_id = f"business_other_{token}"
    internal_id = f"internal_{token}"
    other_internal_id = f"internal_other_{token}"
    object_key = f"sda-tests/{token}/raw"
    kv_key = f"sda-tests/{token}/kv"
    quota_key = f"sda-tests/{token}/quota"
    secret_key = f"sda-tests/{token}/signing-secret"
    lock_key = f"sda-tests/{token}/lease-lock"
    family = f"family_{token}"
    family_internal_id = f"int-tf-{token}"
    adapter = MysqlStorageAdapter(db_url, pool_size=2)

    try:
        docs = adapter.docs()
        original = {
            "internal_id": internal_id,
            "marker": token,
            "state": "created",
            "created_at": "2026-10-26T00:00:00Z",
        }
        docs.save(kind, business_id, project_id, original)
        docs.save(kind, other_business_id, other_project_id, {
            "internal_id": other_internal_id,
            "marker": f"other-{token}",
            "state": "other",
            "created_at": "2026-10-26T00:00:01Z",
        })
        assert docs.get(internal_id) == original
        assert docs.get_by_business_id(kind, business_id) == original

        updated = {**original, "state": "updated"}
        docs.save(kind, business_id, project_id, updated)
        assert docs.get(internal_id) == updated
        project_rows = docs.list(kind, project_id=project_id, filters={"marker": token})
        assert [row["internal_id"] for row in project_rows] == [internal_id]
        assert docs.count(kind, project_id=project_id, filters={"state": "updated"}) == 1
        # project/filter 双重约束验证，不会读到同 kind 的另一条测试记录。
        assert docs.list(kind, project_id=project_id, filters={"marker": f"other-{token}"}) == []

        objects = adapter.objects()
        assert objects.put(object_key, b"mysql-raw-evidence", "application/octet-stream") == object_key
        assert objects.exists(object_key) is True
        assert objects.get(object_key) == b"mysql-raw-evidence"

        kv = adapter.kv()
        kv.set(kv_key, {"version": 1})
        assert kv.get(kv_key) == {"version": 1}
        kv.set(kv_key, {"version": 2})
        assert kv.get(kv_key) == {"version": 2}
        kv.set(kv_key, "expired", ttl_seconds=0)
        assert kv.get(kv_key) is None

        # 同一随机键的第二次预留会在锁行事务中看到第一次 consumed，因而被拒绝。
        assert adapter.consume_quota(quota_key, amount=3, limit=5, ttl_seconds=60) is True
        assert adapter.consume_quota(quota_key, amount=3, limit=5, ttl_seconds=60) is False

        # 秘密值绝不写入断言输出；只比较进程内哈希以验证重启前后的同键稳定读取。
        secret_hash = hash(adapter.get_or_create_secret(secret_key))
        assert hash(adapter.get_or_create_secret(secret_key)) == secret_hash

        assert adapter.acquire_lock(lock_key, "worker-a", ttl_seconds=60) is True
        assert adapter.acquire_lock(lock_key, "worker-b", ttl_seconds=60) is False
        assert adapter.release_lock(lock_key, "worker-b") is False
        # 仅将本测试自己的随机锁行置为过去，验证到期 owner 可接管；不等待真实时钟。
        with adapter._runtime.cursor(write=True) as cur:  # noqa: SLF001 - 测试限定随机锁行
            cur.execute(
                """UPDATE sda_locks SET expires_at=UTC_TIMESTAMP(6) - INTERVAL 1 MICROSECOND
                   WHERE lock_key=%s""",
                (lock_key,),
            )
        assert adapter.acquire_lock(lock_key, "worker-b", ttl_seconds=60) is True
        assert adapter.release_lock(lock_key, "worker-b") is True

        docs.save("token_family", family, None, {
            "internal_id": family_internal_id, "fam": family, "gen": 0, "revoked": False,
        })
        assert adapter.advance_token_family(family, 0) == "advanced"
        assert adapter.advance_token_family(family, 0) == "replayed"
        assert adapter.advance_token_family(family, 1) == "revoked"
        assert adapter.advance_token_family(f"missing_{token}", 0) == "missing"
    finally:
        # 只清理由本测试随机 token 创建的单条文档/对象/KV/锁，绝不扫描或清空表。
        try:
            adapter.objects().delete(object_key)
            adapter.kv().delete(kv_key)
            adapter.kv().delete(secret_key)
            # 配额不是 StorageAdapter 公共契约的一部分；只按本测试随机键执行定点删除。
            with adapter._runtime.cursor(write=True) as cur:  # noqa: SLF001 - 测试清理唯一测试行
                cur.execute("DELETE FROM sda_quota WHERE quota_key=%s", (quota_key,))
                cur.execute("DELETE FROM sda_locks WHERE lock_key=%s", (lock_key,))
            for internal in (internal_id, other_internal_id, family_internal_id):
                try:
                    adapter.docs().delete(internal)
                except NotFoundError:
                    pass
        finally:
            adapter.close()
