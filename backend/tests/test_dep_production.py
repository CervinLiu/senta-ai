"""生产部署验证测试（SDA-DEP-004）：存储路径派生、生产 Profile 启动、
备份恢复演练、Docker 契约静态校验、环境变量清单完整性。"""

from __future__ import annotations

import io
import json
import sqlite3
import tarfile
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config
from senta.ops.backup import (
    BackupError,
    backup_instance,
    restore_instance,
    verify_backup,
)
from senta.storage.factory import _resolve_storage_paths, create_storage

REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------- 存储路径派生（D-057） ----------

def test_storage_paths_derived_from_data_dir():
    db_url, object_dir = _resolve_storage_paths({"data_dir": "/data"})
    assert db_url == "sqlite:////data/sda.db"
    assert object_dir == "/data/objects"


def test_storage_paths_empty_string_treated_as_absent():
    db_url, object_dir = _resolve_storage_paths(
        {"data_dir": "/data", "db_url": "", "object_dir": ""}
    )
    assert db_url == "sqlite:////data/sda.db"
    assert object_dir == "/data/objects"


def test_storage_paths_explicit_config_wins():
    cfg = {"data_dir": "/data", "db_url": "sqlite:///./data/sda-dev.db",
           "object_dir": "./data/objects"}
    db_url, object_dir = _resolve_storage_paths(cfg)
    assert db_url == "sqlite:///./data/sda-dev.db"
    assert object_dir == "./data/objects"


def test_production_profile_storage_uses_data_dir(tmp_path):
    cfg = load_config("production", apply_env=False)
    cfg["storage"]["data_dir"] = str(tmp_path)
    db_url, object_dir = _resolve_storage_paths(cfg["storage"])
    assert db_url == f"sqlite:///{tmp_path}/sda.db"
    create_storage(cfg)  # 构造即迁移落库
    assert (tmp_path / "sda.db").exists()


# ---------- 生产 Profile 启动（健康检查/监控联动） ----------

def _production_config(tmp_path: Path) -> dict:
    cfg = load_config("production", apply_env=False)
    cfg["storage"] = {"backend": "sqlite", "data_dir": str(tmp_path),
                      "db_url": "", "object_dir": ""}
    cfg["models"]["enabled"] = False
    # 生产契约（SDA-SEC-001）：真实密钥显式注入，不用默认开发密钥
    cfg["api"]["api_key"] = "sk-test-placeholder-not-a-real-key"
    cfg["auth"]["token_secret"] = "prod-test-token-secret"
    return cfg


def test_production_app_health_and_metrics(tmp_path):
    app = create_app(_production_config(tmp_path))
    client = TestClient(app)
    resp = client.get("/v1/health")
    assert resp.status_code == 200, resp.text
    # 2.0.0（D-117/D-122）：health 迁入六字段信封（原裸载荷豁免被否决）
    body = resp.json()["data"]
    assert body["status"] == "ok"
    assert body["migration"]["current_version"] == body["migration"]["latest_version"]

    metrics = client.get("/v1/metrics").json()["data"]
    assert metrics["rate_limit"]["enabled"] is False  # 生产默认关闭，语义显式
    assert metrics["alerts"]["enabled"] is False
    assert metrics["migration"]["current_version"] >= 1


def test_production_governance_enabled_end_to_end(tmp_path):
    cfg = _production_config(tmp_path)
    cfg["server"] = {"rate_limit": {"enabled": True, "requests_per_minute": 2},
                     "alerting": {"enabled": True, "error_threshold": 2,
                                  "window_seconds": 60, "cooldown_seconds": 300,
                                  "webhook_url": ""}}
    client = TestClient(create_app(cfg))
    # 观测端点豁免（D-061）：健康检查永不被限流
    assert client.get("/v1/health").status_code == 200
    # 限流生效：第 3 次业务请求被 429 且带 Retry-After
    codes = [client.get("/v1/projects").status_code for _ in range(3)]
    assert codes[2] == 429
    limited = client.get("/v1/projects")
    assert limited.status_code == 429
    assert "Retry-After" in limited.headers
    # 豁免端点持续可用（监控不被限流阻断）
    assert client.get("/v1/health").status_code == 200
    assert client.get("/v1/metrics").status_code == 200
    # 告警随 429 计数并可在 metrics 观测
    metrics = client.get("/v1/metrics").json()["data"]
    assert metrics["rate_limit"]["enabled"] is True
    assert metrics["alerts"]["enabled"] is True
    assert metrics["alerts"]["error_counts"].get("rate_limited", 0) >= 2


# ---------- 备份恢复演练 ----------

def _kernel(tmp_path: Path):
    from senta.kernel import SdaKernel

    return SdaKernel(config=_production_config(tmp_path),
                     storage=create_storage(_production_config(tmp_path)))


def _seed(tmp_path: Path) -> None:
    kernel = _kernel(tmp_path)
    for pid in ("p1", "p2"):
        kernel.docs.save("project", pid, None, {"internal_id": pid, "name": pid})
    kernel.storage.close()  # 停服：连接用后即关


def test_backup_restore_roundtrip(tmp_path):
    _seed(tmp_path)
    pkg = tmp_path / "backup.tar.gz"
    summary = backup_instance(_production_config(tmp_path), pkg)
    assert summary["schema_version"] == 1 and pkg.exists()

    # 模拟数据事故：停服 → 删光项目 → 退出
    kernel = _kernel(tmp_path)
    for doc in kernel.docs.list("project"):
        kernel.docs.delete(doc["internal_id"])
    assert kernel.docs.list("project") == []
    kernel.storage.close()

    result = restore_instance(pkg, _production_config(tmp_path))
    assert result["restored"] is True
    assert result["pre_restore_backup"] is not None

    # 全新实例（模拟重启服务）读回恢复数据
    kernel2 = _kernel(tmp_path)
    assert sorted(d["internal_id"] for d in kernel2.docs.list("project")) == ["p1", "p2"]
    # schema 版本恢复一致
    status = kernel2.docs.migration_status()
    assert status["current_version"] == 1
    kernel2.storage.close()


def test_restore_keeps_pre_restore_copy(tmp_path):
    _seed(tmp_path)
    pkg = tmp_path / "backup.tar.gz"
    backup_instance(_production_config(tmp_path), pkg)

    kernel = _kernel(tmp_path)
    for doc in kernel.docs.list("project"):
        kernel.docs.delete(doc["internal_id"])
    kernel.storage.close()

    result = restore_instance(pkg, _production_config(tmp_path))
    pre = Path(result["pre_restore_backup"])
    assert pre.exists()
    # 恢复前的库（空项目）被原样留存，可回退
    conn = sqlite3.connect(pre)
    rows = conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0]
    conn.close()
    assert rows == 0


def test_restore_refuses_when_db_busy(tmp_path):
    """服务在跑（持写锁）时恢复必须被拒绝（维护操作需停服）。"""
    _seed(tmp_path)
    pkg = tmp_path / "backup.tar.gz"
    backup_instance(_production_config(tmp_path), pkg)
    kernel = _kernel(tmp_path)  # 打开连接并保持
    kernel.docs.list("project")
    conn = kernel.storage.docs()._conn()
    conn.execute("BEGIN IMMEDIATE")  # 持写锁模拟运行中的服务
    with pytest.raises(BackupError, match="停止服务"):
        restore_instance(pkg, _production_config(tmp_path))
    conn.execute("ROLLBACK")
    kernel.storage.close()


def test_restore_removes_stale_wal_sidecars(tmp_path):
    """F-33：恢复必须清 -wal/-shm，否则旧 WAL 重放抹掉恢复成果。"""
    _seed(tmp_path)
    pkg = tmp_path / "backup.tar.gz"
    backup_instance(_production_config(tmp_path), pkg)
    db_file = tmp_path / "sda.db"
    # 构造残留伴随文件（模拟崩溃或旧连接留下的 WAL）
    (tmp_path / "sda.db-wal").write_bytes(b"stale-wal")
    (tmp_path / "sda.db-shm").write_bytes(b"stale-shm")
    restore_instance(pkg, _production_config(tmp_path))
    assert not (tmp_path / "sda.db-wal").exists()
    assert not (tmp_path / "sda.db-shm").exists()
    conn = sqlite3.connect(db_file)
    assert conn.execute("SELECT COUNT(*) FROM entities").fetchone()[0] == 2
    conn.close()


def _read_package(pkg: Path) -> dict[str, bytes]:
    with tarfile.open(pkg, "r:gz") as tar:
        return {m.name: tar.extractfile(m).read()
                for m in tar.getmembers() if m.isfile()}


def _write_package(pkg: Path, members: dict[str, bytes]) -> None:
    with tarfile.open(pkg, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def test_verify_backup_detects_corruption(tmp_path):
    _seed(tmp_path)
    pkg = tmp_path / "backup.tar.gz"
    backup_instance(_production_config(tmp_path), pkg)

    # 重打包：篡改库文件一个字节（manifest 哈希失配）
    members = _read_package(pkg)
    corrupted = bytearray(members["sda.db"])
    corrupted[-1] ^= 0xFF
    members["sda.db"] = bytes(corrupted)
    _write_package(pkg, members)

    with pytest.raises(BackupError, match="哈希不匹配"):
        verify_backup(pkg)


def test_restore_refuses_newer_schema_version(tmp_path):
    _seed(tmp_path)
    pkg = tmp_path / "backup.tar.gz"
    backup_instance(_production_config(tmp_path), pkg)
    members = _read_package(pkg)
    manifest = json.loads(members["manifest.json"])
    manifest["schema_version"] = 999
    members["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    _write_package(pkg, members)
    with pytest.raises(BackupError, match="拒绝恢复"):
        restore_instance(pkg, _production_config(tmp_path))


def test_backup_requires_sqlite_backend(tmp_path):
    cfg = _production_config(tmp_path)
    cfg["storage"]["backend"] = "memory"
    with pytest.raises(BackupError, match="仅支持 sqlite"):
        backup_instance(cfg, tmp_path / "x.tar.gz")


def test_backup_missing_db_raises(tmp_path):
    with pytest.raises(BackupError, match="不存在"):
        backup_instance(_production_config(tmp_path), tmp_path / "x.tar.gz")


def test_restore_rejects_non_backup_package(tmp_path):
    bogus = tmp_path / "bogus.tar.gz"
    with tarfile.open(bogus, "w:gz") as tar:
        data = b"not a backup"
        info = tarfile.TarInfo("readme.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(BackupError):
        verify_backup(bogus)


# ---------- Docker / 部署契约静态校验 ----------

def test_docker_compose_contract():
    """2026-11-07 部署修复：compose 编排的是包根目录的**客户全栈入口**
    （create_hosted_app + 同源前端 / 3000 / /api/client/health），不再是旧的
    docker/Dockerfile（senta serve / 8000）。两套形态的契约在下方分别校验。
    """
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    service = compose["services"]["sda"]
    build = service["build"]
    assert build["context"] == ".."              # backend/ 的父目录 = 全栈包根
    assert build["dockerfile"] == "Dockerfile"   # 根目录 Dockerfile，含 frontend/
    env = service["environment"]
    # customer_config() 的模式开关必须二选一注入，缺一则服务按设计拒绝启动
    assert "DATABASE_URL" in env and "SENTA_LOCAL" in env
    # yaml 里读到的是 Compose 插值表达式，默认值内嵌在 ${VAR:-default} 中
    assert "sqlite:////data/senta.db" in env["SDA_DB_URL"]
    assert "/data/objects" in env["SDA_OBJECT_DIR"]
    assert env["SENTA_FRONTEND_DIR"] == "/app/frontend"
    # 供应商密钥只以 ${VAR:-} 占位注入，不写真实值
    assert "${DEEPSEEK_API_KEY:-}" in str(env) and "${KIMI_API_KEY:-}" in str(env)
    assert service["ports"] == ["${PORT:-3000}:${PORT:-3000}"]
    assert any("/data" in v for v in service["volumes"]), "SQLite 库与证据原件必须落卷"
    assert "/api/client/health" in str(service["healthcheck"]["test"])
    # 生产 MySQL 拆到叠加文件：主文件若含 ${VAR:?}，本地模式解析期就会被拖崩
    assert "mysql" not in compose["services"]


def test_framework_dockerfile_contract():
    """旧框架单独运行镜像仍保留自己的契约，不与客户全栈入口混装。"""
    dockerfile = (REPO_ROOT / "docker" / "Dockerfile").read_text(encoding="utf-8")
    assert "/v1/health" in dockerfile
    assert '"serve"' in dockerfile      # CMD 调用 senta serve 子命令
    assert "8000" in dockerfile


def test_root_dockerfile_contract():
    """客户全栈镜像：非 root 运行、/data 可写、客户入口与健康检查。"""
    # 源码包（pkg2）把 Dockerfile 放在 backend 的上一层；归档运行包（pkg1/08）自己就是根。
    # 两种布局都要能验，不能因为摆法不同就把构建契约测成"文件不存在"。
    candidates = [REPO_ROOT.parent / "Dockerfile", REPO_ROOT / "Dockerfile"]
    path = next((c for c in candidates if c.exists()), None)
    assert path is not None, f"未找到 Dockerfile：{candidates}"
    root = path.read_text(encoding="utf-8")
    assert "create_hosted_app" in root
    assert "USER senta" in root
    assert "/data/objects" in root and "chown" in root
    assert "HEALTHCHECK" in root and "/api/client/health" in root


def test_mysql_overlay_contract():
    """叠加文件用 :? 做密码 fail-fast，并让 sda 等待 mysql 健康。"""
    overlay = yaml.safe_load((REPO_ROOT / "docker-compose.mysql.yml").read_text(encoding="utf-8"))
    env = overlay["services"]["mysql"]["environment"]
    assert ":?" in env["MYSQL_PASSWORD"]
    assert ":?" in env["MYSQL_ROOT_PASSWORD"]
    assert overlay["services"]["sda"]["depends_on"]["mysql"]["condition"] == "service_healthy"


def test_env_example_covers_hosted_vars():
    """客户容器入口的实际变量必须在 .env.example 中有定义。"""
    content = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("DATABASE_URL", "SENTA_LOCAL", "SDA_OBJECT_DIR", "PORT",
                "SENTA_MONTHLY_ALLOWANCE_CNY", "SENTA_DAILY_TASKS",
                "MYSQL_PASSWORD", "MYSQL_ROOT_PASSWORD"):
        assert f"{key}=" in content, f".env.example 缺少客户入口变量 {key}"


def test_cli_backup_restore_commands_exist():
    from senta.cli import main

    for argv in (["backup", "--help"], ["restore", "--help"], ["verify-backup", "--help"]):
        with pytest.raises(SystemExit) as exc:  # --help 触发 SystemExit(0)
            main(argv)
        assert exc.value.code == 0


def test_env_example_covers_required_vars():
    content = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("SDA_PROFILE", "SDA_DATA_DIR", "SDA_DB_URL", "SDA_API_KEY",
                "SDA_API_HOST", "SDA_API_PORT", "SDA_MODEL_BASE_URL",
                "SDA_MODEL_API_KEY", "SDA_CORS_ORIGINS"):
        assert f"{key}=" in content, f".env.example 缺少 {key}"


def test_governance_env_overrides(monkeypatch):
    """生产运维开关可经环境变量注入（无需改 YAML）。"""
    monkeypatch.setenv("SDA_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("SDA_RATE_LIMIT_RPM", "60")
    monkeypatch.setenv("SDA_ALERTING_ENABLED", "1")
    monkeypatch.setenv("SDA_ALERTING_ERROR_THRESHOLD", "5")
    monkeypatch.setenv("SDA_ALERTING_WEBHOOK_URL", "https://hooks.example/alert")
    monkeypatch.setenv("SDA_TENANT_HEADER", "X-Project-Id")
    cfg = load_config("production")
    assert cfg["server"]["rate_limit"] == {"enabled": True, "requests_per_minute": 60}
    assert cfg["server"]["alerting"]["enabled"] is True
    assert cfg["server"]["alerting"]["error_threshold"] == 5
    assert cfg["server"]["alerting"]["webhook_url"] == "https://hooks.example/alert"
    assert cfg["api"]["tenant_header"] == "X-Project-Id"
