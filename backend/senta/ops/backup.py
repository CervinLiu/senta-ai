"""实例级备份与恢复（SDA-DEP-004，D-058）。

与 `senta/io/data.py` 的项目级备份（DataManager.backup/restore，文档层导出）
不同，本模块负责**整库实例级**热备：SQLite 在线备份（不阻塞写）+ 对象目录 +
manifest（含 schema 迁移版本）。恢复前自动留存当前库（.pre-restore 时间戳副本），
保证"恢复"本身可回退；备份版本高于代码已知版本时拒绝恢复（防旧代码写坏新库）。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from senta.core.errors import SDAError
from senta.storage.factory import _resolve_storage_paths
from senta.storage.migrations import SDA_MIGRATIONS

MANIFEST_NAME = "manifest.json"
DB_NAME = "sda.db"
OBJECTS_NAME = "objects"


class BackupError(SDAError):
    """备份/恢复失败（缺库/包损坏/版本不兼容/目标不可写）。"""

    code = "backup_error"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _resolve_instance_paths(config: dict) -> tuple[Path, Path]:
    """从配置解析 (db_path, object_dir)。"""
    storage_cfg = config.get("storage", {})
    if storage_cfg.get("backend") != "sqlite":
        raise BackupError("实例级备份仅支持 sqlite 后端",
                          {"backend": storage_cfg.get("backend")})
    db_url, object_dir = _resolve_storage_paths(storage_cfg)
    db_path = Path(db_url.replace("sqlite:///", "", 1))
    return db_path, Path(object_dir)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _schema_version(db_path: Path) -> int | None:
    if not db_path.exists():
        return None
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1"
        ).fetchone()
        return int(row[0]) if row else None
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()


def _hot_copy(src_path: Path, dst_path: Path) -> None:
    """sqlite 在线备份 API 复制（含 WAL 已提交内容，不阻塞写）。"""
    src = sqlite3.connect(src_path)
    try:
        dst = sqlite3.connect(dst_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def backup_instance(config: dict, out_path: str | Path) -> dict:
    """整库热备到 out_path（.tar.gz）。返回 manifest 摘要。"""
    db_path, object_dir = _resolve_instance_paths(config)
    out = Path(out_path)
    if not db_path.exists():
        raise BackupError("数据库文件不存在，无法备份", {"db_path": str(db_path)})
    out.parent.mkdir(parents=True, exist_ok=True)

    schema_version = _schema_version(db_path)
    with tempfile.TemporaryDirectory(prefix="sda-backup-") as tmp:
        tmp_dir = Path(tmp)
        staged_db = tmp_dir / DB_NAME
        _hot_copy(db_path, staged_db)

        staged_objects = tmp_dir / OBJECTS_NAME
        object_count = 0
        if object_dir.is_dir():
            shutil.copytree(object_dir, staged_objects)
            object_count = sum(1 for p in staged_objects.rglob("*") if p.is_file())

        manifest = {
            "kind": "sda-instance-backup",
            "created_at": _now_iso(),
            "profile": config.get("profile", "unknown"),
            "db_sha256": _file_sha256(staged_db),
            "schema_version": schema_version,
            "object_count": object_count,
            "code_latest_migration": max((m.version for m in SDA_MIGRATIONS), default=0),
        }
        (tmp_dir / MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        with tarfile.open(out, "w:gz") as tar:
            tar.add(tmp_dir / MANIFEST_NAME, arcname=MANIFEST_NAME)
            tar.add(staged_db, arcname=DB_NAME)
            if staged_objects.is_dir():
                tar.add(staged_objects, arcname=OBJECTS_NAME)

    return {
        "path": str(out),
        "size_bytes": out.stat().st_size,
        "schema_version": schema_version,
        "object_count": object_count,
        "created_at": manifest["created_at"],
    }


def _read_manifest(extract_dir: Path) -> dict:
    manifest_path = extract_dir / MANIFEST_NAME
    if not manifest_path.exists():
        raise BackupError("备份包缺少 manifest.json", {"extract_dir": str(extract_dir)})
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise BackupError(f"manifest.json 解析失败: {exc}") from exc
    if manifest.get("kind") != "sda-instance-backup":
        raise BackupError("不是 SDA 实例备份包", {"kind": manifest.get("kind")})
    return manifest


def _safe_extract(tar: tarfile.TarFile, dest: Path) -> None:
    """解包备份（Python 3.12+ 用 data 过滤器防路径穿越；旧版裸解包——备份包来源受控）。"""
    try:
        tar.extractall(dest, filter="data")
    except TypeError:  # pragma: no cover - 旧版 Python 无 filter 参数
        tar.extractall(dest)


def verify_backup(backup_path: str | Path) -> dict:
    """校验备份包完整性（manifest + db 哈希 + 版本兼容性），不落盘。"""
    path = Path(backup_path)
    if not path.exists():
        raise BackupError("备份文件不存在", {"path": str(path)})
    with tempfile.TemporaryDirectory(prefix="sda-verify-") as tmp:
        with tarfile.open(path, "r:gz") as tar:
            _safe_extract(tar, Path(tmp))
        extract_dir = Path(tmp)
        manifest = _read_manifest(extract_dir)
        staged_db = extract_dir / DB_NAME
        if not staged_db.exists():
            raise BackupError("备份包缺少 sda.db")
        actual = _file_sha256(staged_db)
        if actual != manifest.get("db_sha256"):
            raise BackupError("备份包数据库校验失败（哈希不匹配）",
                              {"expected": manifest.get("db_sha256"), "actual": actual})
        code_latest = max((m.version for m in SDA_MIGRATIONS), default=0)
        backup_version = manifest.get("schema_version") or 0
        if backup_version > code_latest:
            raise BackupError(
                "备份库版本高于当前代码，拒绝恢复（请先升级代码）",
                {"backup_schema_version": backup_version, "code_latest_migration": code_latest},
            )
        return {
            "valid": True,
            "created_at": manifest.get("created_at"),
            "profile": manifest.get("profile"),
            "schema_version": backup_version,
            "object_count": manifest.get("object_count", 0),
        }


def _assert_db_idle(db_path: Path) -> None:
    """恢复前探测：另一连接持有写锁（服务仍在运行）则拒绝。

    实例级恢复是维护操作：必须先停服（见上线检查单）。空闲的残留连接不持锁，
    探测放行；但停服契约依然要求旧服务进程退出，否则其缓存连接会在被使用时
    触发 WAL I/O 错误（删除的 -shm 映射所致）。
    """
    probe = sqlite3.connect(db_path, timeout=1.0)
    try:
        probe.execute("BEGIN IMMEDIATE")  # WAL 模式下取写锁；被占用即失败
        probe.execute("ROLLBACK")
    except sqlite3.OperationalError as exc:
        raise BackupError(
            "数据库被其他连接占用，请先停止服务再恢复（维护操作）",
            {"db_path": str(db_path)},
        ) from exc
    finally:
        probe.close()


def restore_instance(backup_path: str | Path, config: dict,
                     dry_run: bool = False) -> dict:
    """从备份包恢复整库。dry_run 只校验；实恢复前自动留存当前库副本。"""
    path = Path(backup_path)
    summary = verify_backup(path)
    if dry_run:
        return {**summary, "dry_run": True, "restored": False}

    db_path, object_dir = _resolve_instance_paths(config)
    _assert_db_idle(db_path)
    with tempfile.TemporaryDirectory(prefix="sda-restore-") as tmp:
        with tarfile.open(path, "r:gz") as tar:
            _safe_extract(tar, Path(tmp))
        extract_dir = Path(tmp)

        pre_restore = None
        if db_path.exists():
            pre_restore = db_path.with_name(
                f"{db_path.name}.pre-restore-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
            )
            _hot_copy(db_path, pre_restore)  # 一致快照（含 WAL 已提交内容）

        # 清除旧库的 WAL/SHM 伴随文件（F-33）：主库被替换后，残留的旧 -wal 会被
        # 新连接重放，把恢复成果抹回旧状态。恢复属维护操作，执行前应停服（见上线检查单）。
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                sidecar.unlink()

        db_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(extract_dir / DB_NAME, db_path)

        staged_objects = extract_dir / OBJECTS_NAME
        if staged_objects.is_dir():
            if object_dir.exists():
                shutil.rmtree(object_dir)
            shutil.copytree(staged_objects, object_dir)

    return {
        **summary,
        "dry_run": False,
        "restored": True,
        "db_path": str(db_path),
        "pre_restore_backup": str(pre_restore) if pre_restore else None,
    }
