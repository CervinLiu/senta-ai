#!/usr/bin/env python3
"""GeoIP 月更脚本（SDA-GOV-009，2.0.0）：更新 GeoLite2-Country.mmdb。

用法：
    python3 scripts/update_geoip.py [--db-path data/geoip/GeoLite2-Country.mmdb]
                                    [--license-key <MAXMIND_LICENSE_KEY>]
    （license key 也可走环境变量 MAXMIND_LICENSE_KEY；db-path 缺省取
     环境变量 SDA_ISOLATION_GEOIP_DB_PATH 或仓库默认路径）

语义（对齐 03-技术研发方案 §7.2）：
- 成功：下载 → 归档提取 .mmdb → 临时副本校验可打开 → 原子替换；
- 失败：保留 last-known-good 旧库（绝不删除或清空），落
  ops.geoip_update_failed 审计事件 + error 日志 + 告警管理器计数；
- 退出码：0 = 成功；1 = 失败（旧库保留）。
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = "data/geoip/GeoLite2-Country.mmdb"

# 直接 `python3 scripts/update_geoip.py` 运行时脚本目录先进 sys.path，
# 需把仓库根补回去才能导入 senta（与 `python3 -m senta.cli` 同口径）
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

logger = logging.getLogger("senta.geoip.update")


def _resolve_db_url() -> str:
    return os.environ.get("SDA_DB_URL") or "sqlite:///./data/sda.db"


def _record_failure_audit(error: str, db_path: str) -> None:
    """失败审计（best-effort）：库不可写不阻断退出码语义。"""
    try:
        from senta.governance.audit import AuditLog
        from senta.storage.sqlite import SqliteDocuments

        raw = _resolve_db_url()
        if raw.startswith("sqlite:///"):
            sqlite_path = raw[len("sqlite:///"):]
            docs = SqliteDocuments(sqlite_path)
            AuditLog(docs).record(
                "ops.geoip_update_failed",
                actor="ops-script",
                entity_type="geoip_database",
                entity_id=db_path,
                payload={"reason": "geoip_monthly_update_failed",
                         "error": error,
                         "last_known_good_preserved": True},
            )
    except Exception as exc:  # 审计失败只记日志，不影响主流程
        logger.error("失败审计落库异常（不影响旧库保留）: %s", exc)


def _alert_failure(error: str) -> None:
    """告警管理器计数（best-effort）：sink 落日志，无 webhook 时不外发。"""
    try:
        from senta.governance.alerting import AlertManager

        AlertManager(error_threshold=1,
                     sink=lambda alert: logger.error(
                         "GeoIP 月更告警触发: %s", alert.to_dict())
                     ).record_error("geoip_update_failed", {"error": error})
    except Exception as exc:
        logger.error("告警管理器异常（不影响旧库保留）: %s", exc)


def main() -> int:
    parser = argparse.ArgumentParser(description="更新 GeoLite2-Country.mmdb")
    parser.add_argument("--db-path",
                        default=os.environ.get("SDA_ISOLATION_GEOIP_DB_PATH")
                        or DEFAULT_DB_PATH)
    parser.add_argument("--license-key",
                        default=os.environ.get("MAXMIND_LICENSE_KEY", ""))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    from senta.isolation.geoip import update_database

    result = update_database(args.db_path, args.license_key)
    if result.get("ok"):
        logger.info("GeoIP 更新成功: %s（%s 字节, build_epoch=%s）",
                    result["dest"], result.get("bytes"),
                    result.get("build_epoch"))
        return 0
    error = str(result.get("error", "未知错误"))
    logger.error("GeoIP 更新失败（旧库保留）: %s", error)
    _record_failure_audit(error, args.db_path)
    _alert_failure(error)
    return 1


if __name__ == "__main__":
    sys.exit(main())
