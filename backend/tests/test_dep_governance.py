"""部署治理测试（SDA-DEP-002）：限流 / 错误告警 / 数据库迁移与回滚 / API 装配。

覆盖清单：
 1 限流：窗口内放行、超限拒绝、拒绝给 retry_after、窗口滑动后恢复
 3 限流：按 key 隔离（一个租户超限不影响其他）
 4 限流：limit 非法值拒绝
 5 告警：阈值触发、冷却抑制、窗口过期重新计数
 6 告警：sink 收到告警；webhook 失败不影响主链路
 7 告警：alerts 列表与 error_counts 可查
 8 迁移：空库 migrate 到最新、幂等重复执行
 9 迁移：status 报告 pending/applied/current
10 迁移：rollback 逆序执行 down_sql 并删除记录
11 迁移：迁移失败（坏 SQL）抛 MigrationError 且不留记录
12 迁移：版本号重复/乱序注册拒绝
13 存储：SqliteDocuments 经迁移建表，重开库不重复应用
14 存储：回滚后表消失，再 migrate 恢复
15 API：限流开启后超限返回 429 + 错误信封 + Retry-After
16 API：告警开启后 5xx 计数并触发（审计可见）
17 API：/metrics 暴露限流/告警/迁移状态
18 API：/health 暴露迁移版本
19 API：默认配置（治理关闭）行为不变
"""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config
from senta.governance.alerting import Alert, AlertManager
from senta.governance.ratelimit import RateLimiter
from senta.storage.migrations import (
    SDA_MIGRATIONS,
    Migration,
    MigrationError,
    MigrationRunner,
)


# ---------- 限流 ----------

def test_rate_limiter_allows_within_limit():
    limiter = RateLimiter(limit=3, window_seconds=60.0)
    results = [limiter.check("t1", now=100.0) for _ in range(3)]
    assert all(r.allowed for r in results)
    assert results[-1].remaining == 0


def test_rate_limiter_blocks_over_limit_with_retry_after():
    limiter = RateLimiter(limit=2, window_seconds=60.0)
    limiter.check("t1", now=100.0)
    limiter.check("t1", now=110.0)
    blocked = limiter.check("t1", now=120.0)
    assert blocked.allowed is False
    assert blocked.retry_after_seconds == pytest.approx(40.0)  # 最早请求 100 滑出 160


def test_rate_limiter_window_slides():
    limiter = RateLimiter(limit=2, window_seconds=60.0)
    limiter.check("t1", now=100.0)
    limiter.check("t1", now=110.0)
    assert limiter.check("t1", now=120.0).allowed is False
    # 161s 后最早请求已滑出窗口 → 放行
    assert limiter.check("t1", now=161.0).allowed is True


def test_rate_limiter_isolated_by_key():
    limiter = RateLimiter(limit=1, window_seconds=60.0)
    assert limiter.check("a", now=1.0).allowed is True
    assert limiter.check("a", now=2.0).allowed is False
    assert limiter.check("b", now=2.0).allowed is True  # 不影响其他租户


def test_rate_limiter_rejects_invalid_limit():
    with pytest.raises(ValueError):
        RateLimiter(limit=0)


# ---------- 告警 ----------

def test_alert_manager_triggers_at_threshold():
    manager = AlertManager(error_threshold=3, window_seconds=60, cooldown_seconds=300)
    alerts = [manager.record_error("http_500", {"path": "/v1/x"}, now=float(i))
              for i in range(3)]
    assert alerts[0] is None and alerts[1] is None
    assert alerts[2] is not None
    assert alerts[2].count == 3 and alerts[2].kind == "http_500"


def test_alert_manager_cooldown_suppresses_repeat():
    # 窗口 600s 覆盖冷却期：冷却过后窗口内计数仍足够，验证"冷却只压制重复告警"
    manager = AlertManager(error_threshold=2, window_seconds=600, cooldown_seconds=300)
    manager.record_error("e", now=1.0)
    first = manager.record_error("e", now=2.0)
    assert first is not None
    # 冷却内再超阈值：不重复告警
    manager.record_error("e", now=3.0)
    assert manager.record_error("e", now=4.0) is None
    # 冷却过后：可再次告警
    again = manager.record_error("e", now=310.0)
    assert again is not None and len(manager.alerts()) == 2


def test_alert_manager_window_expiry_resets_count():
    manager = AlertManager(error_threshold=2, window_seconds=10, cooldown_seconds=0)
    manager.record_error("e", now=1.0)
    assert manager.record_error("e", now=100.0) is None  # 旧错误已滑出，重新计数
    assert manager.record_error("e", now=101.0) is not None


def test_alert_manager_sink_and_webhook_failure_safe():
    received: list[Alert] = []
    manager = AlertManager(error_threshold=1, window_seconds=60, cooldown_seconds=0,
                           webhook_url="http://127.0.0.1:1/unreachable",
                           sink=received.append)
    alert = manager.record_error("e", now=1.0)
    assert alert is not None and received and received[0].alert_id == alert.alert_id
    assert alert.notified is False  # webhook 不可达 → notified=False，但主链路未崩
    assert manager.error_counts()["e"] == 1


def test_alert_manager_rejects_invalid_threshold():
    with pytest.raises(ValueError):
        AlertManager(error_threshold=0)


# ---------- 数据库迁移 ----------

def _runner(tmp_path, migrations=None) -> MigrationRunner:
    db = str(tmp_path / "m.db")
    return MigrationRunner(lambda: sqlite3.connect(db), migrations or SDA_MIGRATIONS), db


def test_migrate_fresh_db_to_latest(tmp_path):
    runner, db = _runner(tmp_path)
    assert runner.current_version() == 0
    assert runner.status()["pending"] == [m.version for m in SDA_MIGRATIONS]
    applied = runner.migrate()
    assert applied == [m.version for m in SDA_MIGRATIONS]
    assert runner.current_version() == runner.latest_version()
    assert runner.status()["pending"] == []
    # 表真的建出来了
    with sqlite3.connect(db) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"entities", "kv_store", "schema_migrations"} <= tables


def test_migrate_idempotent(tmp_path):
    runner, _db = _runner(tmp_path)
    assert runner.migrate() == [1]
    assert runner.migrate() == []  # 重复执行为空操作


def test_migrate_target_version(tmp_path):
    migrations = [
        Migration(1, "m1", "CREATE TABLE t1(a INTEGER);", "DROP TABLE t1;"),
        Migration(2, "m2", "CREATE TABLE t2(a INTEGER);", "DROP TABLE t2;"),
        Migration(3, "m3", "CREATE TABLE t3(a INTEGER);", "DROP TABLE t3;"),
    ]
    runner, db = _runner(tmp_path, migrations)
    assert runner.migrate(target=2) == [1, 2]
    assert runner.current_version() == 2
    assert runner.status()["pending"] == [3]


def test_rollback_reverses_in_order(tmp_path):
    migrations = [
        Migration(1, "m1", "CREATE TABLE t1(a INTEGER);", "DROP TABLE t1;"),
        Migration(2, "m2", "CREATE TABLE t2(a INTEGER);", "DROP TABLE t2;"),
    ]
    runner, db = _runner(tmp_path, migrations)
    runner.migrate()
    assert runner.rollback(target_version=0) == [2, 1]  # 逆序
    assert runner.current_version() == 0
    with sqlite3.connect(db) as conn:
        tables = {r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "t1" not in tables and "t2" not in tables
    # 回滚后可重新迁移
    assert runner.migrate() == [1, 2]


def test_migration_failure_leaves_no_record(tmp_path):
    migrations = [
        Migration(1, "ok", "CREATE TABLE t1(a INTEGER);", "DROP TABLE t1;"),
        Migration(2, "bad", "CREATE TABLE bad_sql syntax error here;", "SELECT 1;"),
    ]
    runner, _db = _runner(tmp_path, migrations)
    runner.migrate(target=1)
    with pytest.raises(MigrationError):
        runner.migrate(target=2)
    assert runner.current_version() == 1  # 失败迁移不留记录
    assert runner.status()["pending"] == [2]


def test_migration_registry_validates(tmp_path):
    with pytest.raises(MigrationError):
        MigrationRunner(lambda: sqlite3.connect(":memory:"), [])
    dup = [Migration(1, "a", "SELECT 1;", "SELECT 1;"),
           Migration(1, "b", "SELECT 1;", "SELECT 1;")]
    with pytest.raises(MigrationError):
        MigrationRunner(lambda: sqlite3.connect(":memory:"), dup)
    out_of_order = [Migration(2, "b", "SELECT 1;", "SELECT 1;"),
                    Migration(1, "a", "SELECT 1;", "SELECT 1;")]
    with pytest.raises(MigrationError):
        MigrationRunner(lambda: sqlite3.connect(":memory:"), out_of_order)


# ---------- 存储集成 ----------

def test_sqlite_documents_applies_migrations(tmp_path):
    from senta.storage.sqlite import SqliteDocuments

    db = str(tmp_path / "sda.db")
    docs = SqliteDocuments(db)
    status = docs.migration_status()
    assert status["current_version"] == 1 and status["pending"] == []
    docs.save("project", "p1", None,
              {"internal_id": "p1", "project_id": "p1", "name": "迁移测试"})
    # 重开库：不重复应用，数据仍在
    docs2 = SqliteDocuments(db)
    assert docs2.migration_status()["current_version"] == 1
    assert docs2.get_by_business_id("project", "p1")["name"] == "迁移测试"


def test_sqlite_rollback_and_remigrate(tmp_path):
    from senta.storage.sqlite import SqliteDocuments, _connect
    from senta.storage.migrations import SDA_MIGRATIONS as M

    db = str(tmp_path / "sda.db")
    docs = SqliteDocuments(db)
    runner = MigrationRunner(lambda: _connect(db), M)
    runner.rollback(target_version=0)
    assert docs.migration_status()["current_version"] == 0
    runner.migrate()
    assert docs.migration_status()["current_version"] == 1


# ---------- API 装配 ----------

def _client(**server_cfg) -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["server"] = server_cfg
    return TestClient(create_app(config))


def _sqlite_client(tmp_path, **server_cfg) -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "sqlite",
                         "db_url": f"sqlite:///{tmp_path / 'gov.db'}",
                         "object_dir": str(tmp_path / "objects")}
    config["server"] = server_cfg
    return TestClient(create_app(config))


def test_api_rate_limit_returns_429():
    client = _client(rate_limit={"enabled": True, "requests_per_minute": 3})
    headers = {"X-Tenant-Id": "tenant-a"}
    # 观测端点豁免（D-061）：健康检查永不被限流
    assert client.get("/v1/health", headers=headers).status_code == 200
    for _ in range(3):
        assert client.get("/v1/projects", headers=headers).status_code in (200, 401)
    blocked = client.get("/v1/projects", headers=headers)
    assert blocked.status_code == 429
    body = blocked.json()
    assert body["error"]["code"] == "rate_limited"
    assert "Retry-After" in blocked.headers
    # 其他租户不受影响
    assert client.get("/v1/projects", headers={"X-Tenant-Id": "tenant-b"}).status_code != 429


def test_api_alerting_on_5xx():
    client = _client(alerting={"enabled": True, "error_threshold": 2,
                               "window_seconds": 60, "cooldown_seconds": 300})
    manager = client.app.state.alert_manager
    assert manager is not None
    # 触发两个 500（不存在的路由由 FastAPI 返回 404，这里直接调 record 模拟 5xx 路径）
    for _ in range(2):
        manager.record_error("http_500", {"path": "/v1/x"})
    alerts = manager.alerts()
    assert len(alerts) == 1
    # 告警已落审计（不可删改）
    audit_events = client.app.state.kernel.docs.list("audit_event", limit=100)
    assert any(e.get("event_type") == "ops.alert" for e in audit_events)


def test_api_metrics_exposes_governance(tmp_path):
    client = _sqlite_client(tmp_path,
                            rate_limit={"enabled": True, "requests_per_minute": 10},
                            alerting={"enabled": True, "error_threshold": 5})
    resp = client.get("/v1/metrics")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["rate_limit"]["enabled"] is True
    assert data["alerts"]["enabled"] is True
    assert data["migration"]["current_version"] >= 1


def test_api_health_exposes_migration(tmp_path):
    client = _sqlite_client(tmp_path)
    resp = client.get("/v1/health")
    assert resp.status_code == 200
    # 2.0.0（D-122）：health 迁入六字段信封
    assert resp.json()["data"]["migration"]["current_version"] >= 1


def test_api_governance_disabled_by_default():
    client = _client()
    assert client.app.state.rate_limiter is None
    assert client.app.state.alert_manager is None
    # 行为不变：正常放行
    for _ in range(5):
        assert client.get("/v1/health").status_code == 200
