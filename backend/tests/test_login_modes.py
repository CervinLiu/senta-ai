"""三种登录方式契约（SDA 2.0.0，2026-11-08 用户口述规格落地）。

覆盖：
1. 本机登录：校验码同时作为账号与密码；换设备（设备指纹不同）即使记得校验码也登录不了。
2. 邮箱登录：未接验证码服务，「邮箱 + 密码」直接注册，之后同一组凭据登录。
3. 内测码登录：游客身份、随机生成、上限 20 个、独立命名空间单独保存，不与商业化账号混存。

所有测试走真实客户入口 + 文件型 SQLite，不发任何真实供应商请求。
"""
from __future__ import annotations

import json
import sqlite3
import uuid

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("SENTA_LOCAL", "1")
    monkeypatch.delenv("SENTA_GUEST_CODES", raising=False)
    db = tmp_path / "login.db"
    monkeypatch.setenv("SDA_DB_URL", f"sqlite:///{db}")
    monkeypatch.setenv("SDA_OBJECT_DIR", str(tmp_path / "objects"))
    fe = tmp_path / "frontend"
    fe.mkdir()
    (fe / "index.html").write_text("<!doctype html><title>login-test</title>", encoding="utf-8")
    return db, str(fe)


def _app(frontend_dir):
    from senta.api.hosted import create_hosted_app
    return create_hosted_app(frontend_dir=frontend_dir)


def _auth(data: dict) -> dict:
    return {"Authorization": "Bearer " + data["access_token"]}


def _register(client, mode, login, password="", device_secret=""):
    body = {"mode": mode, "login": login, "password": password, "device_secret": device_secret}
    return client.post("/api/client/auth/register", json=body)


def _login(client, mode, login, password="", device_secret=""):
    body = {"mode": mode, "login": login, "password": password, "device_secret": device_secret}
    return client.post("/api/client/auth/login", json=body)


LOCAL_CODE = "SENTA-1A2B3C4D-5E6F7A8B"
DEVICE_A = "device-secret-aaaa-0000-1111"
DEVICE_B = "device-secret-bbbb-9999-8888"


# --------------------------------------------------------------- 本机登录


def test_local_register_then_login_same_device(env):
    db, fe = env
    c = TestClient(_app(fe))
    r = _register(c, "local", LOCAL_CODE, device_secret=DEVICE_A)
    assert r.status_code == 200, r.text
    first = r.json()["data"]
    assert first["account"]["mode"] == "local"
    assert first["account"]["device_bound"] is True
    tenant = first["user_id"]

    again = _login(c, "local", LOCAL_CODE, device_secret=DEVICE_A)
    assert again.status_code == 200, again.text
    assert again.json()["data"]["user_id"] == tenant
    assert again.json()["data"]["account"]["login_count"] == 2


def test_local_login_from_another_device_is_rejected(env):
    """用户原话：换设备即使还记得校验码也无法登录。"""
    db, fe = env
    c = TestClient(_app(fe))
    assert _register(c, "local", LOCAL_CODE, device_secret=DEVICE_A).status_code == 200
    denied = _login(c, "local", LOCAL_CODE, device_secret=DEVICE_B)
    assert denied.status_code == 403
    assert denied.json()["error"]["details"]["reason"] == "device_mismatch"
    # 同一设备仍然可以登录，说明拒绝的是设备而不是账号被锁
    assert _login(c, "local", LOCAL_CODE, device_secret=DEVICE_A).status_code == 200


def test_local_login_auto_registers_on_first_visit(env):
    """同一台设备首次进入：一次请求完成注册+登录，避免预期内的 401 往返。"""
    db, fe = env
    c = TestClient(_app(fe))
    r = c.post("/api/client/auth/login", json={
        "mode": "local", "login": LOCAL_CODE, "device_secret": DEVICE_A, "auto_register": True,
    })
    assert r.status_code == 200, r.text
    assert r.json()["data"]["account"]["mode"] == "local"
    # auto_register 只在「账号不存在」时生效；换设备仍被设备绑定挡住
    denied = c.post("/api/client/auth/login", json={
        "mode": "local", "login": LOCAL_CODE, "device_secret": DEVICE_B, "auto_register": True,
    })
    assert denied.status_code == 403


def test_email_does_not_auto_register(env):
    db, fe = env
    c = TestClient(_app(fe))
    r = c.post("/api/client/auth/login", json={
        "mode": "email", "login": "ghost@example.com", "password": "correct-horse-1", "auto_register": True,
    })
    assert r.status_code == 401


def test_local_register_requires_code_as_password(env):
    db, fe = env
    c = TestClient(_app(fe))
    r = _register(c, "local", LOCAL_CODE, password="another-password", device_secret=DEVICE_A)
    assert r.status_code == 400
    assert "校验码" in r.json()["error"]["message"]


def test_local_register_requires_device_fingerprint(env):
    db, fe = env
    c = TestClient(_app(fe))
    r = _register(c, "local", LOCAL_CODE, device_secret="short")
    assert r.status_code == 400


# --------------------------------------------------------------- 邮箱登录


def test_email_register_without_verification_then_login(env):
    db, fe = env
    c = TestClient(_app(fe))
    r = _register(c, "email", "student@example.com", "correct-horse-1")
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["account"]["mode"] == "email"
    assert data["account"]["login_masked"].startswith("s***@")
    tenant = data["user_id"]

    assert _login(c, "email", "student@example.com", "wrong-password").status_code == 401
    ok = _login(c, "email", "student@example.com", "correct-horse-1")
    assert ok.status_code == 200
    assert ok.json()["data"]["user_id"] == tenant


def test_email_duplicate_registration_conflicts(env):
    db, fe = env
    c = TestClient(_app(fe))
    assert _register(c, "email", "dup@example.com", "correct-horse-1").status_code == 200
    assert _register(c, "email", "dup@example.com", "correct-horse-1").status_code == 409


def test_email_validation(env):
    db, fe = env
    c = TestClient(_app(fe))
    assert _register(c, "email", "not-an-email", "correct-horse-1").status_code == 400
    assert _register(c, "email", "ok@example.com", "short").status_code == 400


# --------------------------------------------------------------- 内测码（游客）


def test_guest_codes_are_capped_at_twenty_and_separate(env):
    db, fe = env
    app = _app(fe)
    c = TestClient(app)
    from senta.auth.login_modes import LoginService, MAX_GUEST_CODES
    roster = LoginService(app).roster()
    assert MAX_GUEST_CODES == 20
    assert len(roster) == 20
    assert len({item["code"] for item in roster}) == 20

    code = roster[0]["code"]
    first = c.post("/api/client/auth/guest", json={"code": code})
    assert first.status_code == 200, first.text
    assert first.json()["data"]["account"]["kind"] == "guest"
    assert first.json()["data"]["user_id"].startswith("anon-")
    second = c.post("/api/client/auth/guest", json={"code": code})
    assert second.json()["data"]["user_id"] == first.json()["data"]["user_id"]
    assert c.post("/api/client/auth/guest", json={"code": "SENTA-GUEST-ZZZZZZ"}).status_code == 401


def test_guest_roster_is_stored_in_separate_namespace(env):
    """那 20 个内测码账号单独简单保存，不与商业化账号（acct-*）混淆。"""
    db, fe = env
    app = _app(fe)
    c = TestClient(app)
    assert _register(c, "email", "commercial@example.com", "correct-horse-1").status_code == 200
    from senta.auth.login_modes import LoginService
    roster = LoginService(app).roster()
    c.post("/api/client/auth/guest", json={"code": roster[0]["code"]})

    with sqlite3.connect(db) as conn:
        guest_rows = conn.execute("SELECT key FROM kv_store WHERE key LIKE 'guest:v1:%'").fetchall()
        acct_rows = conn.execute("SELECT key FROM kv_store WHERE key LIKE 'acct:v1:%'").fetchall()
    assert len(guest_rows) == 1 + 20  # 名单索引 + 20 个独立码记录
    assert guest_rows and acct_rows
    assert not any(key.startswith("acct:") for (key,) in guest_rows)
    assert not any(key.startswith("guest:") for (key,) in acct_rows)


def test_guest_codes_exported_to_file(env):
    db, fe = env
    app = _app(fe)
    from senta.auth.login_modes import LoginService
    roster = LoginService(app).roster()
    export = db.parent / "guest_codes.txt"
    assert export.exists()
    lines = [ln for ln in export.read_text(encoding="utf-8").splitlines() if ln.startswith("SENTA-GUEST-")]
    assert len(lines) == len(roster) == 20
    assert set(lines) == {item["code"] for item in roster}


# --------------------------------------------------------------- 持久化与隔离


def test_account_data_survives_restart(env):
    """应用重启（新实例、同一数据库）后，凭邮箱密码仍能读回完整记录。"""
    db, fe = env
    first_app = _app(fe)
    c1 = TestClient(first_app)
    reg = _register(c1, "email", "persist@example.com", "correct-horse-1")
    h1 = _auth(reg.json()["data"])
    pid = c1.post("/v2/projects", json={"name": "持久化项目"}, headers=h1).json()["data"]["project_id"]

    second_app = _app(fe)
    c2 = TestClient(second_app)
    login = _login(c2, "email", "persist@example.com", "correct-horse-1")
    assert login.status_code == 200
    h2 = _auth(login.json()["data"])
    projects = c2.get("/v2/projects", headers=h2).json()["data"]
    assert [p["project_id"] for p in projects] == [pid]
    me = c2.get("/api/client/auth/me", headers=h2).json()["data"]
    assert me["projects"] == 1


def test_two_accounts_cannot_see_each_other(env):
    db, fe = env
    c = TestClient(_app(fe))
    a = _register(c, "email", "a@example.com", "correct-horse-1").json()["data"]
    b = _register(c, "email", "b@example.com", "correct-horse-2").json()["data"]
    ha, hb = _auth(a), _auth(b)
    pid = c.post("/v2/projects", json={"name": "A 的项目"}, headers=ha).json()["data"]["project_id"]
    assert c.get(f"/v2/projects/{pid}", headers=hb).status_code == 403
    assert c.get("/v2/projects", headers=hb).json()["data"] == []


def test_password_and_login_are_not_stored_in_plaintext(env):
    db, fe = env
    c = TestClient(_app(fe))
    _register(c, "email", "secret@example.com", "correct-horse-1")
    _register(c, "local", LOCAL_CODE, device_secret=DEVICE_A)
    with sqlite3.connect(db) as conn:
        rows = conn.execute("SELECT key, value FROM kv_store WHERE key LIKE 'acct:v1:id:%'").fetchall()
    blob = json.dumps([{k: v} for k, v in rows])
    assert "correct-horse-1" not in blob
    assert DEVICE_A not in blob
    assert "pbkdf2_sha256$" in blob
    # 本机校验码只以掩码形式出现，明文不入库
    assert LOCAL_CODE not in blob


def test_me_reports_account_and_counts(env):
    db, fe = env
    c = TestClient(_app(fe))
    data = _register(c, "email", "me@example.com", "correct-horse-1").json()["data"]
    h = _auth(data)
    c.post("/v2/projects", json={"name": "统计项目"}, headers=h)
    me = c.get("/api/client/auth/me", headers=h).json()["data"]
    assert me["account"]["account_id"] == data["user_id"]
    assert me["account"]["mode"] == "email"
    assert me["projects"] == 1
    assert me["decisions"] == 0
