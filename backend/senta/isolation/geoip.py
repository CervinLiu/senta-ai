"""GeoIP 地理库接入（2.0.0，SDA-GOV-009）：MaxMind GeoLite2 只读定位。

定位与硬约束（与 region.py 同款口径，写进审计与报告）：
- IP 只是路由参考，不是身份证明——geo 结果只喂 RegionResolver 第三步；
- 库缺失/损坏/IP 不在库/解析异常 → "unknown"：绝不抛错、绝不猜；
- 原始 IP 不进本模块任何返回值与日志；脱敏哈希由 RegionResolver 负责；
- 依赖 maxminddb（纯读取器，lazy import）：未配置 geoip 时服务零感知；
- 本产品含 MaxMind GeoLite2 数据（署名合规见 README / API-final.md / OpenAPI）。

月更（scripts/update_geoip.py）：下载 GeoLite2-Country.mmdb → 临时文件校验
可打开 → 原子替换；失败保留 last-known-good 旧库，绝不删除或清空现有库。
"""

from __future__ import annotations

import logging
import os
import tarfile
import tempfile
from pathlib import Path

logger = logging.getLogger("senta.isolation.geoip")

# Region 值（与 senta.isolation.region.Region 字符串对齐，避免循环导入）
MAINLAND_CN = "mainland_cn"
HONG_KONG_MACAU_TW = "hong_kong_macau_tw"
OVERSEA = "oversea"
UNKNOWN = "unknown"

# 中国香港、中国澳门、中国台湾是中国不可分割的一部分（合规路由区域分组）
_HKMT_ISO = frozenset({"HK", "MO", "TW"})

GEOIP_DOWNLOAD_URL = (
    "https://download.maxmind.com/geoip/databases/GeoLite2-Country/download"
)


def iso_to_region(iso_code: object) -> str:
    """ISO 3166-1 alpha-2 国家码 → Region 值。

    CN → mainland_cn；HK/MO/TW → hong_kong_macau_tw；其他有效两位字母码
    → oversea；空/非两位/非字母/异常 → unknown（不猜）。
    """
    if not isinstance(iso_code, str):
        return UNKNOWN
    code = iso_code.strip().upper()
    if len(code) != 2 or not code.isalpha():
        return UNKNOWN
    if code == "CN":
        return MAINLAND_CN
    if code in _HKMT_ISO:
        return HONG_KONG_MACAU_TW
    return OVERSEA


class MaxMindGeoLookup:
    """MaxMind .mmdb 只读查询：lookup() 永不抛错。

    lazy open：首次 available 检查或 lookup 时才打开库文件；打开失败记
    last_error 并进入不可用态，后续 lookup 恒返回 "unknown"。
    """

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = str(db_path)
        self._reader = None
        self._opened = False
        self.last_error: str = ""

    @property
    def db_path(self) -> str:
        return self._db_path

    @property
    def available(self) -> bool:
        if not self._opened:
            self._open()
        return self._reader is not None

    def _open(self) -> None:
        self._opened = True
        try:
            import maxminddb  # lazy：未配置 geoip 时零感知

            self._reader = maxminddb.open_database(self._db_path)
        except Exception as exc:  # 库缺失/损坏/权限 → 不可用态，不抛
            self._reader = None
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("GeoIP 库不可用（%s）：%s", self._db_path,
                           self.last_error)

    def lookup(self, ip: str) -> str:
        """IP → Region 值；任何失败 → "unknown"（绝不抛错）。"""
        if not ip or not isinstance(ip, str):
            return UNKNOWN
        if not self.available:
            return UNKNOWN
        try:
            record = self._reader.get(ip) or {}
            country = record.get("country") or {}
            return iso_to_region(country.get("iso_code"))
        except Exception as exc:  # IP 解析失败/库读取异常 → unknown，不抛
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.warning("GeoIP 查询异常（按 unknown 处理）: %s",
                           self.last_error)
            return UNKNOWN

    def metadata(self) -> dict:
        """库元信息（供 health 暴露）；不含任何 IP 或密钥。"""
        if not self.available:
            return {"available": False, "db_path": self._db_path,
                    "last_error": self.last_error}
        try:
            meta = self._reader.metadata()
            return {
                "available": True,
                "db_path": self._db_path,
                "database_type": getattr(meta, "database_type", ""),
                "build_epoch": int(getattr(meta, "build_epoch", 0) or 0),
                "ip_version": int(getattr(meta, "ip_version", 0) or 0),
            }
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            return {"available": False, "db_path": self._db_path,
                    "last_error": self.last_error}


def _extract_mmdb(archive_path: Path, dest_dir: Path) -> Path | None:
    """从 tar.bz2 归档提取 .mmdb（防路径穿越）；无 .mmdb 返回 None。"""
    with tarfile.open(archive_path, "r:*") as tf:
        member = None
        for candidate in tf.getmembers():
            name = candidate.name
            if not candidate.isfile() or not name.endswith(".mmdb"):
                continue
            if name.startswith("/") or ".." in Path(name).parts:
                logger.warning("跳过可疑归档成员: %s", name)
                continue
            member = candidate
            break
        if member is None:
            return None
        tf.extract(member, dest_dir)
        return dest_dir / member.name


def update_database(dest_path: str | Path, license_key: str, *,
                    edition_id: str = "GeoLite2-Country",
                    timeout: float = 120.0,
                    client: "object | None" = None) -> dict:
    """下载 GeoLite2 .mmdb 并原子替换；失败保留旧库。

    走 download.maxmind.com Basic Auth（license key 为用户名，密码空）。
    校验链：HTTP 200 → 归档内 .mmdb → 临时副本可被 maxminddb 打开 →
    与目标同目录的临时文件 os.replace 原子替换。任一步失败：
    旧库原样保留，返回 {"ok": False, "error": ...}，绝不抛向调用方之外。

    client 参数仅供测试注入（httpx.Client 或兼容对象）；生产不传。
    """
    import httpx

    dest = Path(dest_path)
    result: dict = {"ok": False, "dest": str(dest), "error": ""}
    if not license_key:
        result["error"] = "MaxMind license key 缺失"
        return result
    url = (f"{GEOIP_DOWNLOAD_URL}?edition_id={edition_id}"
           f"&license_key={license_key}&suffix=mmdb.tar.bz2")
    try:
        http = client or httpx.Client(timeout=timeout)
        response = http.get(url)
        if getattr(response, "status_code", 0) != 200:
            result["error"] = f"下载失败: HTTP {getattr(response, 'status_code', '?')}"
            return result
        content = response.content
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            archive = tmp_dir / "geoip.tar.bz2"
            archive.write_bytes(content)
            extracted = _extract_mmdb(archive, tmp_dir)
            if extracted is None:
                result["error"] = "归档中未找到 .mmdb 成员"
                return result
            # 新库必须可打开（防半截/损坏包替换掉好库）
            probe = MaxMindGeoLookup(extracted)
            if not probe.available:
                result["error"] = f"新库校验失败: {probe.last_error}"
                return result
            dest.parent.mkdir(parents=True, exist_ok=True)
            staged = dest.with_name(dest.name + ".tmp")
            staged.write_bytes(extracted.read_bytes())
            os.replace(staged, dest)  # 同目录原子替换
            result["ok"] = True
            result["bytes"] = dest.stat().st_size
            result["build_epoch"] = probe.metadata().get("build_epoch", 0)
            return result
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
