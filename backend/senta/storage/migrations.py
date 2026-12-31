"""数据库迁移与回滚（SDA-DEP-002）：版本化 up/down，应用记录可查，回滚可执行。

设计：
- Migration(version, name, up_sql, down_sql)：版本号全局递增、唯一；
- MigrationRunner 维护 `schema_migrations` 表（version/name/applied_at），
  与业务表同库——迁移状态本身可审计、可备份；
- migrate(target=None)：按版本升序应用未应用的迁移；已是目标版本则空操作（幂等）；
- rollback(target_version)：把高于目标版本的应用记录逆序回滚（down_sql）；
- 事务：每个迁移一个事务，失败即回滚该迁移并抛错，不留半应用状态；
- 与旧版 CREATE TABLE IF NOT EXISTS 的区别：版本化 + 可回滚 + 状态可查。
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    up_sql: str
    down_sql: str


class MigrationError(Exception):
    pass


class MigrationRunner:
    """在 SQLite 连接上执行版本化迁移。conn_factory 返回新连接（每线程/每次一个）。"""

    def __init__(self, conn_factory: Callable[[], sqlite3.Connection],
                 migrations: list[Migration]) -> None:
        if not migrations:
            raise MigrationError("迁移列表不能为空")
        versions = [m.version for m in migrations]
        if len(set(versions)) != len(versions):
            raise MigrationError("迁移版本号必须唯一")
        if versions != sorted(versions):
            raise MigrationError("迁移必须按版本号升序注册")
        self._conn_factory = conn_factory
        self._migrations = sorted(migrations, key=lambda m: m.version)
        self._lock = threading.Lock()

    # ---------- 状态 ----------

    def applied(self) -> list[dict]:
        with self._lock, self._conn_factory() as conn:
            self._ensure_table(conn)
            rows = conn.execute(
                "SELECT version, name, applied_at FROM schema_migrations ORDER BY version"
            ).fetchall()
        return [{"version": r[0], "name": r[1], "applied_at": r[2]} for r in rows]

    def current_version(self) -> int:
        applied = self.applied()
        return applied[-1]["version"] if applied else 0

    def latest_version(self) -> int:
        return self._migrations[-1].version

    def status(self) -> dict:
        applied_versions = {a["version"] for a in self.applied()}
        return {
            "current_version": max(applied_versions) if applied_versions else 0,
            "latest_version": self.latest_version(),
            "applied": self.applied(),
            "pending": [m.version for m in self._migrations if m.version not in applied_versions],
        }

    # ---------- 升迁 ----------

    def migrate(self, target: int | None = None) -> list[int]:
        """应用未应用的迁移直到 target（默认最新）。返回本次应用的版本号列表。"""
        target = self.latest_version() if target is None else int(target)
        applied_versions = {a["version"] for a in self.applied()}
        done: list[int] = []
        for migration in self._migrations:
            if migration.version > target:
                break
            if migration.version in applied_versions:
                continue
            self._apply_one(migration)
            done.append(migration.version)
        return done

    # ---------- 回滚 ----------

    def rollback(self, target_version: int) -> list[int]:
        """逆序回滚高于 target_version 的迁移。返回本次回滚的版本号列表。"""
        applied_versions = {a["version"] for a in self.applied()}
        undone: list[int] = []
        for migration in reversed(self._migrations):
            if migration.version <= target_version or migration.version not in applied_versions:
                continue
            self._revert_one(migration)
            undone.append(migration.version)
        return undone

    # ---------- 内部 ----------

    @staticmethod
    def _split_sql(script: str) -> list[str]:
        """按分号切分简单 DDL 脚本（SDA schema 无触发器/存储过程内的分号，安全）。"""
        statements = []
        for chunk in script.split(";"):
            lines = [ln for ln in chunk.splitlines()
                     if ln.strip() and not ln.strip().startswith("--")]
            stmt = "\n".join(lines).strip()
            if stmt:
                statements.append(stmt)
        return statements

    def _apply_one(self, migration: Migration) -> None:
        with self._lock, self._conn_factory() as conn:
            self._ensure_table(conn)
            try:
                conn.execute("BEGIN")
                for stmt in self._split_sql(migration.up_sql):
                    conn.execute(stmt)
                conn.execute(
                    "INSERT INTO schema_migrations(version, name, applied_at) VALUES(?,?,?)",
                    (migration.version, migration.name,
                     time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
                )
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise MigrationError(
                    f"迁移 {migration.version}（{migration.name}）应用失败: {exc}") from exc

    def _revert_one(self, migration: Migration) -> None:
        with self._lock, self._conn_factory() as conn:
            self._ensure_table(conn)
            try:
                conn.execute("BEGIN")
                for stmt in self._split_sql(migration.down_sql):
                    conn.execute(stmt)
                conn.execute("DELETE FROM schema_migrations WHERE version=?", (migration.version,))
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                try:
                    conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                raise MigrationError(
                    f"迁移 {migration.version}（{migration.name}）回滚失败: {exc}") from exc

    @staticmethod
    def _ensure_table(conn: sqlite3.Connection) -> None:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version INTEGER PRIMARY KEY,"
            " name TEXT NOT NULL,"
            " applied_at TEXT NOT NULL)"
        )


# ---------- SDA 初始 Schema 迁移（从 sqlite.py 的 _SCHEMA 提取为版本 1） ----------

SDA_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS entities (
    internal_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    business_id TEXT NOT NULL,
    project_id TEXT,
    doc TEXT NOT NULL,
    created_at TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_entities_kind_business ON entities(kind, business_id);
CREATE INDEX IF NOT EXISTS idx_entities_project ON entities(project_id, kind);
CREATE INDEX IF NOT EXISTS idx_entities_kind ON entities(kind);
CREATE TABLE IF NOT EXISTS kv_store (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    expires_at REAL
);
"""

SDA_SCHEMA_DOWN_SQL = """
DROP INDEX IF EXISTS idx_entities_kind_business;
DROP INDEX IF EXISTS idx_entities_project;
DROP INDEX IF EXISTS idx_entities_kind;
DROP TABLE IF EXISTS kv_store;
DROP TABLE IF EXISTS entities;
"""

SDA_MIGRATIONS: list[Migration] = [
    Migration(version=1, name="initial_documents_kv_schema",
              up_sql=SDA_SCHEMA_SQL, down_sql=SDA_SCHEMA_DOWN_SQL),
]
