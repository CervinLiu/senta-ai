"""GeoIP 接入测试（SDA-GOV-009，2.0.0）：MaxMind 只读定位 + 月更。

覆盖（对齐 03-技术研发方案 §7.4）：
- 协议级：RegionResolver geo 返回 "unknown" 新分支（basis=policy_default + reason）；
- 文件级：缺失文件 / 损坏文件（随机字节）→ available=False + lookup()=="unknown"，
  且绝不抛错；**不造二进制 .mmdb fixture**（真实库验证留联调期手工烟测）；
- 区域映射：iso_to_region 全分支（CN/HK/MO/TW/US/空/异常）；
- 月更：license 缺失 / HTTP 401 / 归档无 .mmdb / 新库损坏 / 路径穿越成员
  → ok=False 且旧库原样保留（last-known-good）。
"""

from __future__ import annotations

import io
import tarfile
from pathlib import Path

import pytest

from senta.isolation.geoip import (
    MaxMindGeoLookup,
    _extract_mmdb,
    iso_to_region,
    update_database,
)
from senta.isolation.region import Region, RegionResolver


# ---------- ISO → Region 映射 ----------

@pytest.mark.parametrize("iso,expected", [
    ("CN", "mainland_cn"),
    ("cn", "mainland_cn"),          # 大小写不敏感
    (" CN ", "mainland_cn"),        # 空白容忍
    ("HK", "hong_kong_macau_tw"),
    ("MO", "hong_kong_macau_tw"),
    ("TW", "hong_kong_macau_tw"),
    ("US", "oversea"),
    ("JP", "oversea"),
    ("SG", "oversea"),
    ("", "unknown"),
    ("C", "unknown"),               # 单位码
    ("CHN", "unknown"),             # 三位码
    ("12", "unknown"),              # 非字母
    ("C1", "unknown"),
    (None, "unknown"),              # 非字符串不抛错
    (123, "unknown"),
    (["CN"], "unknown"),
])
def test_iso_to_region_all_branches(iso, expected):
    assert iso_to_region(iso) == expected


# ---------- 文件级：缺失 / 损坏 / 异常 IP ----------

def test_lookup_missing_db_never_raises(tmp_path):
    lookup = MaxMindGeoLookup(tmp_path / "nonexistent.mmdb")
    assert lookup.available is False
    assert lookup.last_error
    assert lookup.lookup("1.2.3.4") == "unknown"
    meta = lookup.metadata()
    assert meta["available"] is False and meta["last_error"]


def test_lookup_corrupt_db_never_raises(tmp_path):
    db = tmp_path / "corrupt.mmdb"
    db.write_bytes(b"\x00\x01\x02random-garbage-not-mmdb" * 10)
    lookup = MaxMindGeoLookup(db)
    assert lookup.available is False
    assert lookup.lookup("8.8.8.8") == "unknown"
    assert "mmdb" in lookup.last_error.lower() or "error" in lookup.last_error.lower()


@pytest.mark.parametrize("bad_ip", ["", "not-an-ip", ":::", "999.999.999.999",
                                    "1.2.3.4/24", "x" * 300, None, 12345])
def test_lookup_weird_inputs_return_unknown(tmp_path, bad_ip):
    lookup = MaxMindGeoLookup(tmp_path / "missing.mmdb")
    assert lookup.lookup(bad_ip) == "unknown"  # 库不可用 + 异常入参，双重不抛


# ---------- 协议级：resolver geo-unknown 新分支 ----------

def test_resolver_geo_unknown_falls_to_policy_default():
    resolver = RegionResolver(geo_lookup=lambda ip: "unknown")
    res = resolver.resolve(ip="1.2.3.4")
    assert res.region == Region.UNKNOWN
    assert res.basis == "policy_default"
    assert any("未命中" in r for r in res.reasons)


def test_resolver_geo_hit_still_ip_geo_reference():
    resolver = RegionResolver(geo_lookup=lambda ip: "mainland_cn")
    res = resolver.resolve(ip="1.2.3.4")
    assert res.region == Region.MAINLAND_CN
    assert res.basis == "ip_geo_reference"
    assert res.ip_hash  # 脱敏哈希在，原始 IP 不在
    assert "1.2.3.4" not in str(res.ip_hash)


def test_resolver_garbage_geo_unchanged():
    """存量行为：geo 返回无法识别值 → ValueError 分支（1.0.17 口径不动）。"""
    resolver = RegionResolver(geo_lookup=lambda ip: "mars")
    res = resolver.resolve(ip="1.2.3.4")
    assert res.region == Region.UNKNOWN
    assert res.basis == "policy_default"
    assert any("无法识别" in r for r in res.reasons)


# ---------- 月更：update_database ----------

def _make_tar_bz2(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class _FakeResponse:
    def __init__(self, status_code: int, content: bytes = b"") -> None:
        self.status_code = status_code
        self.content = content


class _FakeClient:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response
        self.requested_url = ""

    def get(self, url: str) -> _FakeResponse:
        self.requested_url = url
        return self._response


def test_update_requires_license_key(tmp_path):
    result = update_database(tmp_path / "db.mmdb", "")
    assert result["ok"] is False
    assert "license" in result["error"]


def test_update_http_401_preserves_old_db(tmp_path):
    dest = tmp_path / "GeoLite2-Country.mmdb"
    sentinel = b"last-known-good-db-bytes"
    dest.write_bytes(sentinel)
    client = _FakeClient(_FakeResponse(401, b"unauthorized"))
    result = update_database(dest, "bad-license", client=client)
    assert result["ok"] is False and "401" in result["error"]
    assert dest.read_bytes() == sentinel  # 旧库原样保留


def test_update_archive_without_mmdb_preserves_old_db(tmp_path):
    dest = tmp_path / "db.mmdb"
    sentinel = b"old-db"
    dest.write_bytes(sentinel)
    client = _FakeClient(_FakeResponse(
        200, _make_tar_bz2({"GeoLite2-Country_20261001/LICENSE.txt": b"license"})))
    result = update_database(dest, "k", client=client)
    assert result["ok"] is False and "mmdb" in result["error"]
    assert dest.read_bytes() == sentinel


def test_update_corrupt_new_db_rejected_preserves_old_db(tmp_path):
    dest = tmp_path / "db.mmdb"
    sentinel = b"old-db"
    dest.write_bytes(sentinel)
    client = _FakeClient(_FakeResponse(
        200, _make_tar_bz2({"GeoLite2-Country_20261001/GeoLite2-Country.mmdb":
                            b"garbage-not-a-real-db"})))
    result = update_database(dest, "k", client=client)
    assert result["ok"] is False and "校验失败" in result["error"]
    assert dest.read_bytes() == sentinel  # 损坏新库不得替换好库
    assert not (tmp_path / "db.mmdb.tmp").exists()  # 无残留临时文件


def test_update_skips_path_traversal_member(tmp_path):
    archive = _make_tar_bz2({"../evil.mmdb": b"x", "GeoLite2-Country.mmdb": b"y"})
    archive_path = tmp_path / "a.tar.bz2"
    archive_path.write_bytes(archive)
    extracted = _extract_mmdb(archive_path, tmp_path / "out")
    # 正序第一个 .mmdb 是 "../evil.mmdb"（可疑，跳过）→ 取到合法成员
    assert extracted is not None
    assert ".." not in str(extracted)
    assert extracted.read_bytes() == b"y"
    assert not (tmp_path / "evil.mmdb").exists()


def test_update_rejects_traversal_only_archive(tmp_path):
    archive_path = tmp_path / "a.tar.bz2"
    archive_path.write_bytes(_make_tar_bz2({"../evil.mmdb": b"x"}))
    assert _extract_mmdb(archive_path, tmp_path / "out") is None


def test_update_download_url_carries_license(tmp_path):
    """license key 走 URL 查询串（MaxMind 免费版下载口径）；不含旧库路径。"""
    client = _FakeClient(_FakeResponse(401))
    update_database(tmp_path / "db.mmdb", "test-license-key", client=client)
    assert "test-license-key" in client.requested_url
    assert "GeoLite2-Country" in client.requested_url


# ---------- 应用装配：库不可用 = 不猜 ----------

def test_app_without_geoip_db_path_does_not_guess():
    """未配 db_path：app.state.geoip 为 None，resolver 无 geo_lookup。"""
    from fastapi.testclient import TestClient

    from senta.api.app import create_app
    from senta.core.config import load_config

    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["isolation"]["voice"] = {"local_enabled": True, "cloud_enabled": False}
    with TestClient(create_app(config)) as client:
        assert client.app.state.geoip is None
        res = client.app.state.region_resolver.resolve(ip="1.2.3.4")
        assert res.region == Region.UNKNOWN and res.basis == "policy_default"


def test_app_with_corrupt_geoip_db_degrades_to_unknown(tmp_path):
    """库损坏：available=False → 不注入 geo_lookup → unknown 不猜。"""
    from fastapi.testclient import TestClient

    from senta.api.app import create_app
    from senta.core.config import load_config

    bad_db = tmp_path / "bad.mmdb"
    bad_db.write_bytes(b"garbage-not-mmdb")
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["isolation"]["voice"] = {"local_enabled": True, "cloud_enabled": False}
    config["isolation"]["geoip"] = {"db_path": str(bad_db)}
    with TestClient(create_app(config)) as client:
        assert client.app.state.geoip is None
        res = client.app.state.region_resolver.resolve(ip="1.2.3.4")
        assert res.region == Region.UNKNOWN
        # health 暴露 geoip 未启用（而非崩溃）
        resp = client.get("/v1/health")
        assert resp.status_code == 200
        assert resp.json()["data"]["geoip"] == {"enabled": False}
