"""2.0.2 beta account persistence: offline fixtures only, never production/API calls."""
import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

from senta.api.app import _install_trace_middleware
from senta.api.beta import BetaChat, BetaChatService, BetaSend, Provider, router
from senta.api.beta_store import BetaStore, NAMESPACE
from senta.auth.identities import IdentityType, Principal, SCOPE_READ, SCOPE_WRITE
from senta.auth.tokens import TokenService
from senta.core.errors import AuthenticationError, ModelUnavailableError, SDAError
from senta.models.base import ModelResponse
from senta.storage.base import MemoryStorageAdapter


def principal(identity="acct-A", tenant="shared-tenant", *, scopes=None, kind=IdentityType.USER):
    return Principal(kind, identity, tenant,
                     frozenset(scopes if scopes is not None else {SCOPE_READ, SCOPE_WRITE}))


def provider(name="deepseek"):
    return Provider(name, "https://" + name + ".invalid/v1", "offline-secret", "offline-model", name)


def send_body(conversation, content="hello", request_id="request-0001", **updates):
    return {"conversation_id": conversation["id"], "expected_version": conversation["version"],
            "request_id": request_id, "content": content, "provider": "auto", **updates}


def forbidden(*args, **kwargs):
    raise AssertionError("Core, decision, gateway, audit or production network was touched")


@pytest.fixture
def account_app(monkeypatch):
    # Block genuine HTTP use even if a regression forgets MockTransport.
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
    app = FastAPI()
    storage = MemoryStorageAdapter()
    storage.docs = forbidden
    storage.objects = forbidden
    for identity, mode in [("acct-A", "email"), ("acct-B", "local")]:
        storage.kv().set("acct:v1:byid:" + identity, {"account_id": identity, "mode": mode})
    storage.kv().set("guest:v1:index", {"items": [{"account_id": "anon-real-guest", "code": "SENTA-GUEST-OFFLINE"}]})
    app.state.kernel = SimpleNamespace(storage=storage, audit=SimpleNamespace(record=forbidden))
    app.state.rate_limiter = SimpleNamespace(check=forbidden)
    app.state.config = {"profile": "test", "auth": {"token_secret": "offline-token-secret"}}
    app.state.token_service = TokenService("offline-token-secret")
    app.state.user_api = None
    captured = []

    def response(request):
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": "actual mock API text"}}]})

    app.state.beta_chat = BetaChatService([provider()], transport=httpx.MockTransport(response))
    app.include_router(router)
    _install_trace_middleware(app, {})

    @app.exception_handler(SDAError)
    async def handle_sda(request, error):
        return JSONResponse(error.to_envelope(), status_code=401 if isinstance(error, AuthenticationError) else 403)

    def headers(identity="acct-A", tenant="shared-tenant", **kwargs):
        pair = app.state.token_service.issue(principal(identity, tenant, **kwargs))
        return {"Authorization": "Bearer " + pair.access_token}

    with TestClient(app) as client:
        yield app, client, headers, captured


def create(client, headers):
    response = client.post("/api/beta/conversations", headers=headers, json={})
    assert response.status_code == 200, response.text
    return response.json()["conversation"]


def test_account_session_requires_customer_login_and_has_no_ephemeral_token(account_app):
    app, client, headers, captured = account_app
    assert client.get("/api/beta/session").status_code == 401
    for identity, kind in [("anon-bootstrap", IdentityType.USER), ("service", IdentityType.SERVICE),
                           ("device", IdentityType.DEVICE)]:
        assert client.get("/api/beta/session", headers=headers(identity, kind=kind)).status_code == 401
    assert client.get("/api/beta/session", headers={"Authorization": "Bearer invalid"}).status_code == 401
    assert client.get("/api/beta/session", headers=headers(scopes={SCOPE_READ, "device:admin"})).status_code == 403
    value = client.get("/api/beta/session", headers=headers()).json()
    assert value["account"] == {"identity_id": "acct-A", "tenant_id": "shared-tenant"}
    assert value["ste"]["connected"] is False
    assert "token" not in value and captured == []
    guest = client.get("/api/beta/session", headers=headers("anon-real-guest"))
    assert guest.status_code == 200 and guest.json()["account"]["identity_id"] == "anon-real-guest"
    assert client.get("/api/beta/session", headers=headers("acct-unregistered")).status_code == 401
    legacy = app.state.beta_chat.session("offline")
    assert client.get("/api/beta/session", headers={"Authorization": "Bearer " + legacy}).status_code == 401


def test_list_open_continue_and_only_same_conversation_messages(account_app):
    app, client, headers, captured = account_app
    auth = headers()
    first = create(client, auth)
    result = client.post("/api/beta/chat", headers=auth, json=send_body(first, "first chat private")).json()
    first = result["conversation"]
    assert [m["role"] for m in first["messages"]] == ["user", "assistant"]
    second = create(client, auth)
    reply = client.post("/api/beta/chat", headers=auth,
                        json=send_body(second, "second chat only", "request-0002"))
    assert reply.status_code == 200
    assert [m["content"] for m in captured[-1]["messages"][1:]] == ["second chat only"]
    opened = client.get("/api/beta/conversations/" + first["id"], headers=auth).json()["conversation"]
    reply = client.post("/api/beta/chat", headers=auth,
                        json=send_body(opened, "continue first", "request-0003"))
    assert reply.status_code == 200
    assert [m["content"] for m in captured[-1]["messages"][1:]] == [
        "first chat private", "actual mock API text", "continue first"]
    assert len(client.get("/api/beta/conversations", headers=auth).json()["conversations"]) == 2
    # Reconstruct service/store: durability is the account KV, not the service object.
    app.state.beta_chat = BetaChatService([])
    stored = client.get("/api/beta/conversations/" + first["id"], headers=auth).json()["conversation"]
    assert len(stored["messages"]) == 4
    keys = set(app.state.kernel.storage.kv()._data)
    assert len([key for key in keys if key.startswith(NAMESPACE)]) == 1
    assert keys - {key for key in keys if key.startswith(NAMESPACE)} == {
        "acct:v1:byid:acct-A", "acct:v1:byid:acct-B", "guest:v1:index"}


@pytest.mark.parametrize("other_identity,other_tenant", [("acct-B", "shared-tenant"), ("acct-A", "other-tenant")])
def test_cross_identity_and_cross_tenant_all_operations_denied(account_app, other_identity, other_tenant):
    app, client, headers, captured = account_app
    owned = create(client, headers())
    foreign = headers(other_identity, other_tenant)
    endpoint = "/api/beta/conversations/" + owned["id"]
    assert client.get("/api/beta/conversations", headers=foreign).json()["conversations"] == []
    assert client.get(endpoint, headers=foreign).status_code == 404
    assert client.delete(endpoint + "?expected_version=0", headers=foreign).status_code == 404
    assert client.post("/api/beta/chat", headers=foreign, json=send_body(owned)).status_code == 404
    assert client.get(endpoint, headers=headers()).status_code == 200 and captured == []
    # A supplied tenant header never overrides the signed tenant/identity.
    assert client.get(endpoint, headers={**foreign, "X-Tenant-Id": "shared-tenant"}).status_code == 404


def test_read_only_account_can_open_but_cannot_write(account_app):
    app, client, headers, captured = account_app
    item = create(client, headers())
    readonly = headers(scopes={SCOPE_READ})
    endpoint = "/api/beta/conversations/" + item["id"]
    assert client.get(endpoint, headers=readonly).status_code == 200
    assert client.post("/api/beta/conversations", headers=readonly).status_code == 403
    assert client.post("/api/beta/chat", headers=readonly, json=send_body(item)).status_code == 403
    assert client.delete(endpoint + "?expected_version=0", headers=readonly).status_code == 403
    assert captured == []


def test_failed_user_saved_before_call_and_explicit_retry_does_not_duplicate(account_app):
    app, client, headers, captured = account_app
    auth = headers(); item = create(client, auth)
    owner = principal()

    def fail(request):
        stored = BetaStore(app.state.kernel.storage.kv()).open(owner, item["id"])
        assert stored["messages"][0]["content"] == "keep this input"
        assert stored["last_request"]["status"] == "pending"
        raise httpx.ReadTimeout("offline", request=request)

    app.state.beta_chat.transport = httpx.MockTransport(fail)
    body = send_body(item, "keep this input")
    failed = client.post("/api/beta/chat", headers=auth, json=body)
    assert failed.status_code == 504
    opened = client.get("/api/beta/conversations/" + item["id"], headers=auth).json()["conversation"]
    assert len(opened["messages"]) == 1 and opened["messages"][0]["status"] == "failed"
    assert client.post("/api/beta/chat", headers=auth, json=body).status_code == 409
    assert app.state.beta_chat.calls == 1
    app.state.beta_chat.transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"choices": [{"message": {"content": "real offline retry"}}]}))
    retry = client.post("/api/beta/chat", headers=auth, json=send_body(
        opened, "keep this input", "request-retry", retry_of="request-0001"))
    assert retry.status_code == 200, retry.text
    messages = retry.json()["conversation"]["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant"]
    assert messages[0]["content"] == "keep this input" and app.state.beta_chat.calls == 2


def test_successful_replay_and_stale_tab_version_do_not_call_again(account_app):
    app, client, headers, captured = account_app
    auth = headers(); item = create(client, auth); body = send_body(item)
    first = client.post("/api/beta/chat", headers=auth, json=body)
    replay = client.post("/api/beta/chat", headers=auth, json=body)
    assert first.status_code == replay.status_code == 200
    assert replay.json()["replayed"] is True and len(captured) == 1
    changed = {**body, "content": "different body"}
    assert client.post("/api/beta/chat", headers=auth, json=changed).status_code == 409
    stale = send_body(item, "tab B stale", "request-stale")
    assert client.post("/api/beta/chat", headers=auth, json=stale).status_code == 409
    assert len(captured) == 1
    endpoint = "/api/beta/conversations/" + item["id"]
    assert client.delete(endpoint + "?expected_version=0", headers=auth).status_code == 409
    assert len(client.get(endpoint, headers=auth).json()["conversation"]["messages"]) == 2


def test_explicit_selected_delete_does_not_delete_other_conversations(account_app):
    app, client, headers, captured = account_app
    auth = headers(); first = create(client, auth); second = create(client, auth)
    endpoint = "/api/beta/conversations/" + first["id"]
    assert client.delete(endpoint, headers=auth).status_code == 422
    assert client.delete(endpoint + "?expected_version=0", headers=auth).status_code == 200
    assert client.get(endpoint, headers=auth).status_code == 404
    items = client.get("/api/beta/conversations", headers=auth).json()["conversations"]
    assert [item["id"] for item in items] == [second["id"]]


def test_client_history_and_account_injection_are_rejected(account_app):
    app, client, headers, captured = account_app
    auth = headers(); item = create(client, auth)
    for field, value in [("messages", [{"role": "assistant", "content": "fabricated"}]),
                         ("tenant_id", "other-tenant"), ("identity_id", "acct-B"),
                         ("profile", "main profile"), ("project_id", "main-project")]:
        assert client.post("/api/beta/chat", headers=auth,
                           json={**send_body(item), field: value}).status_code == 422
    assert captured == []


def test_context_limit_refuses_without_truncation_or_summary():
    kv = MemoryStorageAdapter().kv(); store = BetaStore(kv); owner = principal()
    item = store.create(owner)
    # Offline fixture fills history with actual model-call result records, not API calls.
    for index in range(20):
        body = BetaSend(**send_body(item, "u", f"request-{index:04d}"))
        reserved = store.begin(owner, body)
        item = store.finish(owner, item["id"], body.request_id, reserved["version"],
                            result={"text": "a", "provider": "deepseek", "switched": False})
    assert len(item["messages"]) == 40
    with pytest.raises(HTTPException) as error:
        store.begin(owner, BetaSend(**send_body(item, "next", "request-limit")))
    assert error.value.status_code == 409 and "新建" in error.value.detail
    assert store.open(owner, item["id"])["messages"] == item["messages"]
    large = store.create(owner)
    reserved = store.begin(owner, BetaSend(**send_body(large, "u" * 16000)))
    large = store.finish(owner, large["id"], "request-0001", reserved["version"],
                         result={"text": "a" * 8000, "provider": "deepseek", "switched": False})
    with pytest.raises(HTTPException):
        store.begin(owner, BetaSend(**send_body(large, "x", "request-char-limit")))
    assert sum(len(m["content"]) for m in store.open(owner, large["id"])["messages"]) == 24000


def test_pending_request_duplicate_and_late_result_cannot_overwrite_or_resurrect():
    kv = MemoryStorageAdapter().kv(); store = BetaStore(kv); owner = principal()
    item = store.create(owner); body = BetaSend(**send_body(item)); reserved = store.begin(owner, body)
    with pytest.raises(HTTPException): store.begin(owner, body)
    pending = store.open(owner, item["id"])
    with pytest.raises(HTTPException):
        store.begin(owner, BetaSend(**send_body(pending, "another", "request-0002")))
    store.delete(owner, item["id"], pending["version"])
    with pytest.raises(HTTPException) as error:
        store.finish(owner, item["id"], body.request_id, reserved["version"],
                     result={"text": "late", "provider": "deepseek", "switched": False})
    assert error.value.status_code == 404 and store.list(owner) == []


def test_memory_atomic_writes_across_store_instances():
    kv = MemoryStorageAdapter().kv(); owner = principal(); barrier = threading.Barrier(2)
    item = BetaStore(kv).create(owner)

    def reserve(index):
        barrier.wait()
        try:
            BetaStore(kv).begin(owner, BetaSend(**send_body(item, f"tab {index}", f"request-tab-{index}")))
            return 200
        except HTTPException as error:
            return error.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reserve, [1, 2]))
    assert sorted(results) == [200, 409]
    assert len(BetaStore(kv).open(owner, item["id"])["messages"]) == 1
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: BetaStore(kv).create(owner), range(16)))
    assert len(BetaStore(kv).list(owner)) == 17


def test_personal_provider_secure_adapter_no_platform_fallback_and_no_global_mutation(account_app, monkeypatch):
    from senta.api.user_api import PersonalAdapter
    app, client, headers, captured = account_app
    resolutions = []; requests = []; main_thread = threading.get_ident()
    personal = Provider("personal", "https://personal.invalid/v1", "private-key", "my-model", "generic")

    def resolve(owner):
        resolutions.append((owner.identity_id, threading.get_ident()))
        return personal if owner.identity_id == "acct-A" else None

    def secure_chat(adapter, request):
        requests.append(request)
        assert threading.get_ident() != main_thread
        assert adapter.request_profile == "generic" and request.max_tokens == 1200
        assert request.capability == "fast_chat"
        return ModelResponse(content="secure adapter response")

    app.state.user_api = SimpleNamespace(beta_provider=resolve)
    monkeypatch.setattr(PersonalAdapter, "chat", secure_chat)
    original = dict(app.state.beta_chat.providers)
    item = create(client, headers())
    reply = client.post("/api/beta/chat", headers=headers(), json=send_body(item, provider="kimi"))
    assert reply.status_code == 200 and reply.json()["provider"] == "personal"
    assert reply.json()["switched"] is False and captured == []
    assert app.state.beta_chat.providers == original
    assert "private-key" not in reply.text and len(requests) == 1
    assert resolutions[0][0] == "acct-A"

    def unavailable(adapter, request):
        raise ModelUnavailableError("个人API失败，未切回平台。")

    monkeypatch.setattr(PersonalAdapter, "chat", unavailable)
    failed = create(client, headers())
    assert client.post("/api/beta/chat", headers=headers(),
                       json=send_body(failed, request_id="request-failed")).status_code == 502
    assert captured == [] and app.state.beta_chat.providers == original
    other = create(client, headers("acct-B"))
    reply = client.post("/api/beta/chat", headers=headers("acct-B"), json=send_body(other))
    assert reply.status_code == 200 and reply.json()["provider"] == "deepseek" and len(captured) == 1


def test_legacy_service_chat_and_empty_override_remain_offline():
    service = BetaChatService([provider()], transport=httpx.MockTransport(lambda request: httpx.Response(
        200, json={"choices": [{"message": {"content": "offline answer"}}]})))
    body = BetaChat(messages=[{"role": "user", "content": "legacy"}])
    assert asyncio.run(service.chat(body))["text"] == "offline answer"
    with pytest.raises(HTTPException) as error:
        asyncio.run(service.chat(body, providers_override=[]))
    assert error.value.status_code == 503 and service.calls == 1


def test_unsupported_kv_fails_closed_before_provider_call():
    store = BetaStore(SimpleNamespace(get=forbidden, set=forbidden))
    with pytest.raises(HTTPException) as error: store.create(principal())
    assert error.value.status_code == 503


@pytest.mark.parametrize("reply", ["", "a" * 16001])
def test_invalid_assistant_reply_preserves_user_without_fake_assistant(account_app, reply):
    app, client, headers, captured = account_app
    auth = headers(); item = create(client, auth)
    app.state.beta_chat.transport = httpx.MockTransport(lambda request: httpx.Response(
        200, json={"choices": [{"message": {"content": reply}}]}))
    response = client.post("/api/beta/chat", headers=auth, json=send_body(item, "preserve user"))
    assert response.status_code == 502
    value = client.get("/api/beta/conversations/" + item["id"], headers=auth).json()["conversation"]
    assert len(value["messages"]) == 1 and value["messages"][0]["content"] == "preserve user"
    assert value["last_request"]["status"] == "failed"


def test_sqlite_in_memory_fixture_uses_existing_kv_transaction_and_rolls_back_conflicts():
    # SQLite ':memory:' fixture only: no filesystem, migration, production connection.
    import sqlite3
    from senta.storage.sqlite import SqliteKV
    kv = SqliteKV.__new__(SqliteKV)
    kv._local = threading.local()
    kv._local.conn = sqlite3.connect(":memory:")
    kv._local.conn.row_factory = sqlite3.Row
    kv._local.conn.execute("CREATE TABLE kv_store(key TEXT PRIMARY KEY, value TEXT, expires_at REAL)")
    statements = []; kv._local.conn.set_trace_callback(statements.append)
    try:
        store = BetaStore(kv); owner = principal(); item = store.create(owner)
        body = BetaSend(**send_body(item)); reserved = store.begin(owner, body)
        finished = store.finish(owner, item["id"], body.request_id, reserved["version"],
                                result={"text": "sqlite-memory reply", "provider": "deepseek", "switched": False})
        with pytest.raises(HTTPException) as conflict: store.begin(owner, BetaSend(**send_body(item, request_id="stale-sqlite")))
        assert conflict.value.status_code == 409
        with pytest.raises(HTTPException) as denied: store.open(principal("acct-B"), item["id"])
        assert denied.value.status_code == 404
        assert BetaStore(kv).open(owner, item["id"]) == finished
        assert "BEGIN IMMEDIATE" in statements and "ROLLBACK" in statements
        assert kv._local.conn.execute("SELECT COUNT(*) FROM kv_store").fetchone()[0] == 1
    finally:
        kv._local.conn.close()


def test_mysql_recording_fixture_rolls_back_preserving_http_conflicts_and_ownership():
    import copy
    from contextlib import contextmanager
    from typing import cast
    from senta.storage.mysql import MysqlKV, MysqlStorageError, _MysqlRuntime

    class Cursor:
        def __init__(self, runtime): self.runtime = runtime; self.row = None
        def execute(self, sql, params):
            self.runtime.statements.append(sql)
            if sql.startswith("INSERT INTO sda_kv"):
                self.runtime.rows.setdefault(params[0], params[1])
            elif sql.startswith("SELECT value FROM sda_kv"):
                value = self.runtime.rows.get(params[0])
                self.row = {"value": value} if value is not None else None
            elif sql.startswith("UPDATE sda_kv"):
                self.runtime.rows[params[1]] = params[0]
            else:
                raise AssertionError("Unexpected SQL/table")
        def fetchone(self): return self.row

    class RecordingRuntime:
        def __init__(self):
            self.rows = {}; self.statements = []; self.rollbacks = 0; self.lock = threading.RLock()
        @contextmanager
        def cursor(self, write=False):
            with self.lock:
                before = copy.deepcopy(self.rows)
                try:
                    yield Cursor(self)
                except Exception as error:
                    self.rows = before; self.rollbacks += 1
                    # Match _MysqlRuntime error boundary: plain HTTPException is masked.
                    if isinstance(error, ValueError): raise
                    raise MysqlStorageError("recorded storage failure") from None

    runtime = RecordingRuntime(); kv = MysqlKV(cast(_MysqlRuntime, runtime)); store = BetaStore(kv); owner = principal()
    item = store.create(owner)
    body = BetaSend(**send_body(item)); reserved = store.begin(owner, body)
    item = store.finish(owner, item["id"], body.request_id, reserved["version"],
                        result={"text": "mysql recorded reply", "provider": "deepseek", "switched": False})
    snapshot = copy.deepcopy(runtime.rows)
    with pytest.raises(HTTPException) as conflict:
        store.delete(owner, item["id"], 0)
    assert conflict.value.status_code == 409
    with pytest.raises(HTTPException) as denied:
        store.delete(principal("acct-B"), item["id"], 0)
    assert denied.value.status_code == 404
    assert runtime.rows == snapshot and runtime.rollbacks == 2
    assert store.open(owner, item["id"])["messages"] == item["messages"]
    assert any(sql.endswith("FOR UPDATE") for sql in runtime.statements)
    assert all(key.startswith(NAMESPACE) for key in runtime.rows)


def test_real_anon_prefixed_invite_account_can_save_open_and_continue(account_app):
    app, client, headers, captured = account_app
    auth = headers("anon-real-guest", "anon-real-guest")
    item = create(client, auth)
    first = client.post("/api/beta/chat", headers=auth, json=send_body(item, "guest message"))
    assert first.status_code == 200
    endpoint = "/api/beta/conversations/" + item["id"]
    opened = client.get(endpoint, headers=auth).json()["conversation"]
    reply = client.post("/api/beta/chat", headers=auth,
                        json=send_body(opened, "guest continues", "request-guest-next"))
    assert reply.status_code == 200 and len(reply.json()["conversation"]["messages"]) == 4
    assert client.get(endpoint, headers=headers()).status_code == 404
    assert len(captured) == 2
