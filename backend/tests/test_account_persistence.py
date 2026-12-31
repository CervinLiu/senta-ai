"""账号级数据持久化与恢复契约（SDA 2.0.0，2026-11-08 用户澄清后补齐）。

用户边界：「不要改动后端账号体系」= 不写死本机登录（给邮箱密码让路），
**不是**不介入后端、不存数据。要求项目上下文持久化、可反复查看/修改/分享，
即使应用被删除，只要账号未注销仍能看到完整记录。

本测试用真实客户入口 + 文件型 SQLite 验证这条往返链路；不发任何真实供应商请求。
"""
from __future__ import annotations

import sqlite3
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def hosted_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SENTA_LOCAL", "1")
    monkeypatch.setenv("SDA_DB_URL", f"sqlite:///{tmp_path}/accounts.db")
    monkeypatch.setenv("SDA_OBJECT_DIR", str(tmp_path / "objects"))
    # 测试自包含的最小静态页：资料包（framework-only）也能跑，不依赖真实 frontend/
    fe = tmp_path / "frontend"
    fe.mkdir()
    (fe / "index.html").write_text("<!doctype html><title>account-test</title>", encoding="utf-8")
    return tmp_path, str(fe)


def _app(frontend_dir):
    from senta.api.hosted import create_hosted_app
    return create_hosted_app(frontend_dir=frontend_dir)


def _bootstrap(client, key=None, mode="invite"):
    body = {} if key is None else {"account_key": key, "account_mode": mode}
    r = client.post("/api/client/bootstrap", json=body)
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _auth(data):
    return {"Authorization": "Bearer " + data["access_token"]}


def test_full_record_recovery_after_app_removal(hosted_env):
    """核心：应用/浏览器数据清除后，只凭稳定标识恢复完整记录，并可继续查改分享。"""
    _, fe = hosted_env
    app = _app(fe)
    key = "BETA-" + uuid.uuid4().hex[:10].upper()

    # ---- 第一次进入：建项目、写会话与消息、建决策 ----
    c1 = TestClient(app)
    b1 = _bootstrap(c1, key, "invite")
    assert b1["account"]["recovered"] is False
    assert b1["account"]["credential_type"] == "anonymous"
    account_id = b1["account"]["account_id"]
    h1 = _auth(b1)

    pid = c1.post("/v2/projects", json={"name": "账号恢复验证项目"}, headers=h1).json()["data"]["project_id"]
    cid = c1.post(f"/v2/projects/{pid}/conversations", json={"title": "初次会话"},
                  headers=h1).json()["data"]["conversation_id"]
    msg = c1.post(f"/v2/conversations/{cid}/messages",
                  json={"content": "我在这台设备上做的第一个决策背景", "use_model": False}, headers=h1)
    assert msg.status_code == 200, msg.text
    did = c1.post(f"/v2/projects/{pid}/decisions", json={"problem": "要不要换工作"},
                  headers=h1).json()["data"]["decision_id"]
    ws1 = c1.get(f"/api/client/workspace/{pid}?conversation_id={cid}", headers=h1).json()["data"]
    n_messages = len(ws1["messages"])
    assert n_messages >= 1

    # ---- 模拟「应用删除」：全新客户端，不携带任何旧 token / 本地凭据 ----
    c2 = TestClient(app)
    b2 = _bootstrap(c2, key, "invite")
    assert b2["account"]["recovered"] is True
    assert b2["account"]["account_id"] == account_id
    assert b2["user_id"] == account_id
    h2 = _auth(b2)

    # 完整记录仍在
    projects = c2.get("/v2/projects", headers=h2).json()["data"]
    assert any(p["project_id"] == pid for p in projects), "恢复后项目列表丢失"
    ws2 = c2.get(f"/api/client/workspace/{pid}?conversation_id={cid}", headers=h2).json()["data"]
    assert len(ws2["messages"]) == n_messages, "恢复后会话消息丢失或被删"
    assert any("第一个决策背景" in str(m.get("content", "")) for m in ws2["messages"])
    assert any(d["decision_id"] == did for d in ws2["decisions"]), "恢复后决策丢失"

    # 可反复修改
    r = c2.patch(f"/v2/projects/{pid}", json={"description": "恢复后继续修改"}, headers=h2)
    assert r.status_code == 200
    got = c2.get(f"/v2/projects/{pid}", headers=h2).json()["data"]
    assert got["description"] == "恢复后继续修改"

    # 可分享（导出为纯代码路径，不依赖真实模型验证）
    brief = c2.get(f"/v2/decisions/{did}/export?format=brief", headers=h2)
    assert brief.status_code == 200 and brief.text.strip(), "恢复后决策简报不可导出"
    proj_export = c2.get(f"/v2/projects/{pid}/export", headers=h2)
    assert proj_export.status_code == 200 and proj_export.text.strip(), "恢复后项目档案不可导出"


def test_different_stable_keys_are_isolated(hosted_env):
    """不同标识 → 不同持久租户；跨租户读取仍 403（鉴权核心未改动）。"""
    _, fe = hosted_env
    app = _app(fe)
    c1, c2 = TestClient(app), TestClient(app)
    b1 = _bootstrap(c1, "BETA-ALPHA-0001", "invite")
    b2 = _bootstrap(c2, "BETA-OMEGA-0002", "invite")
    assert b1["user_id"] != b2["user_id"]
    pid = c1.post("/v2/projects", json={"name": "仅属于 A"}, headers=_auth(b1)).json()["data"]["project_id"]
    assert c2.get(f"/api/client/workspace/{pid}", headers=_auth(b2)).status_code == 403


def test_invite_and_local_modes_are_distinct(hosted_env):
    """内测码走匿名账户、本机账户走持久本地账户；同一标识不同模式互不串号。"""
    _, fe = hosted_env
    app = _app(fe)
    c1, c2 = TestClient(app), TestClient(app)
    inv = _bootstrap(c1, "SAME-STABLE-KEY", "invite")
    loc = _bootstrap(c2, "SAME-STABLE-KEY", "local")
    assert inv["account"]["credential_type"] == "anonymous"
    assert loc["account"]["credential_type"] == "local_account"
    assert inv["user_id"] != loc["user_id"]
    assert loc["account"]["account_id"].startswith("acct-")


def test_plaintext_stable_key_never_persisted(hosted_env):
    """稳定标识明文绝不落库：kv_store 里只有 HMAC 派生索引。"""
    tmp_path, fe = hosted_env
    app = _app(fe)
    key = "SECRET-BETA-CODE-1234"
    _bootstrap(TestClient(app), key, "local")
    conn = sqlite3.connect(str(tmp_path / "accounts.db"))
    try:
        rows = conn.execute("SELECT key, value FROM kv_store").fetchall()
    finally:
        conn.close()
    blob = "\n".join(f"{k}{v}" for k, v in rows)
    assert key not in blob, "稳定标识明文泄漏到数据库"
    assert any(str(k).startswith("account:v2:") for k, _ in rows), "账号映射未落库"


def test_legacy_bootstrap_unchanged_without_key(hosted_env):
    """未携带 account_key 时行为完全向后兼容：仍随机匿名、不返回 account 字段。"""
    _, fe = hosted_env
    app = _app(fe)
    a = _bootstrap(TestClient(app))
    b = _bootstrap(TestClient(app))
    assert a["user_id"].startswith("anon-")
    assert a["user_id"] != b["user_id"]
    assert "account" not in a


@pytest.mark.parametrize("key,mode", [("abc", "invite"), ("valid-key", "bad-mode")])
def test_invalid_binding_rejected(hosted_env, key, mode):
    """输入校验：标识过短 / 模式非法一律拒绝，不创建会话。"""
    _, fe = hosted_env
    c = TestClient(_app(fe))
    r = c.post("/api/client/bootstrap", json={"account_key": key, "account_mode": mode})
    assert r.status_code == 400, r.text


def test_capabilities_declares_mainline_and_recovery(hosted_env):
    """能力声明如实区分：模型语言层未验证 ≠ 判断/分享/规则引擎不可用。"""
    _, fe = hosted_env
    c = TestClient(_app(fe))
    b = _bootstrap(c, "BETA-CAPS-0001", "invite")
    caps = c.get("/api/client/capabilities", headers=_auth(b)).json()["data"]
    assert caps["rule_engine"]["status"] == "available"
    assert caps["sharing"]["status"] == "available"
    assert caps["account_recovery"]["status"] == "available"
    assert caps["models"]["deepseek"] != "verified", "不得伪造已验证"
    assert caps["chat"] == "unavailable", "真实语言层仍应如实标注未通电"


def test_restart_keeps_account_mapping(hosted_env):
    """服务重启后映射仍可恢复（pepper 由持久化 seed 派生，不随进程变化）。"""
    _, fe = hosted_env
    key = "BETA-RESTART-0001"
    app1 = _app(fe)
    b1 = _bootstrap(TestClient(app1), key, "local")
    if hasattr(app1.state.kernel.storage, "close"):
        app1.state.kernel.storage.close()
    app2 = _app(fe)  # 同一 SQLite 文件，等价服务重启
    b2 = _bootstrap(TestClient(app2), key, "local")
    assert b2["account"]["recovered"] is True
    assert b2["account"]["account_id"] == b1["account"]["account_id"]
