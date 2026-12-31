"""Offline hosted contracts. No real vendor or managed database is called here."""
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from senta.api.hosted import create_hosted_app
from senta.api.hosted_models import BoundedAdapter, HostedModelBoundary
from senta.core.config import load_config
from senta.core.errors import BudgetExceededError
from senta.models.base import ModelRequest, ModelResponse


@pytest.fixture
def client():
    config = load_config("test", apply_env=False)
    config["profile"] = "production"
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "offline-hosted-test-deployment-key"
    config["auth"]["token_secret"] = "offline-hosted-test-signing-secret-not-a-live-credential"
    config["models"].update(enabled=False, fallback_order=[], cache_enabled=False)
    config["client"] = {"monthly_allowance_cny": 100, "daily_tasks": 12}
    config["isolation"]["voice"] = {"local_enabled": False, "cloud_enabled": False}
    frontend = Path(os.getenv("SENTA_FRONTEND_DIR", str(Path(__file__).resolve().parents[2] / "frontend")))
    if not (frontend / "index.html").exists():
        pytest.skip("hosted frontend not present in framework-only layout")
    app = create_hosted_app(config=config, frontend_dir=frontend)
    with TestClient(app) as c:
        yield c


def anonymous(c):
    r = c.post("/api/client/bootstrap", json={})
    assert r.status_code == 200, r.text
    return {"Authorization": "Bearer " + r.json()["data"]["access_token"]}


def test_hosted_health_routes_and_no_unauthorized_access(client):
    assert client.get("/api/client/health").status_code == 200
    routes = client.get("/manus-routes.json").json()["routes"]
    assert {item["path"] for item in routes} == {"/", "/beta/", "/api-settings/", "/ste/"}
    assert all(item["title"] for item in routes)
    r = client.get("/v2/projects")
    assert r.status_code == 401
    assert r.json()["ok"] is False
    assert client.get("/v2/admin/tenants").status_code == 403
    assert client.get("/").headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'self'" not in client.get("/").headers["content-security-policy"]
    assert "mock" not in client.app.state.gateway.adapters


def test_context_identity_and_conversation_ownership_cannot_be_mutated(client):
    a, b = anonymous(client), anonymous(client)
    pa = client.post("/v2/projects", headers=a, json={"name": "A test"}).json()["data"]["project_id"]
    pb = client.post("/v2/projects", headers=b, json={"name": "B test"}).json()["data"]["project_id"]
    cb = client.post(f"/v2/projects/{pb}/conversations", headers=b, json={}).json()["data"]["conversation_id"]
    assert client.post(f"/v2/projects/{pa}/decisions", headers=a, json={"problem": "x", "conversation_id": cb}).status_code == 403
    context = client.post(f"/v2/projects/{pa}/decisions", headers=a, json={"problem": "original"}).json()["data"]
    did = context["decision_id"]
    for field, value in (("project_id", pb), ("internal_id", "foreign-id"), ("version", 900), ("decision_id", "forged")):
        assert client.patch(f"/v2/decisions/{did}/context", headers=a, json={field: value}).status_code == 400
    r = client.patch(f"/v2/decisions/{did}/context", headers=a, json={**context, "problem": "changed"})
    assert r.status_code == 200, r.text
    assert r.json()["data"]["project_id"] == pa
    assert r.json()["data"]["version"] == context["version"] + 1
    assert client.get(f"/v2/decisions/{did}", headers=b).status_code == 403
    assert client.get(f"/api/client/workspace/{pa}", headers=b).status_code == 403


def test_project_delete_cleans_client_analysis_and_original_objects(client):
    headers = anonymous(client)
    pid = client.post("/v2/projects", headers=headers, json={"name": "Delete test"}).json()["data"]["project_id"]
    kernel = client.app.state.kernel
    for kind in ("client_task", "client_analysis"):
        kernel.docs.save(kind, f"{kind}-test", pid, {"internal_id": f"int-{kind}-test", "project_id": pid})
    uploaded = client.post(f"/v2/projects/{pid}/evidence", headers=headers,
                           files={"file": ("test.txt", b"public synthetic test", "text/plain")})
    assert uploaded.status_code == 200, uploaded.text
    evidence = kernel.list_evidence(pid)[0]
    assert kernel.storage.objects().exists(evidence.raw_ref)
    r = client.delete(f"/v2/projects/{pid}", headers=headers)
    assert r.status_code == 200, r.text
    assert not kernel.docs.list("client_task", project_id=pid)
    assert not kernel.docs.list("client_analysis", project_id=pid)
    assert not kernel.storage.objects().exists(evidence.raw_ref)


def test_every_actual_adapter_call_reserves_budget_without_retry(client):
    class OfflineAdapter:
        name = "deepseek"
        api_key = "offline-test-value-not-a-real-key"
        chat_model = "offline-contract-test"
        calls = 0
        def chat(self, request):
            self.calls += 1
            return ModelResponse(content="offline only", provider="deepseek", adapter="deepseek", model=self.chat_model)
    boundary = HostedModelBoundary(client.app)
    inner = OfflineAdapter()
    wrapped = BoundedAdapter(inner, boundary)
    client.app.state.config["client"]["monthly_allowance_cny"] = 0.0001
    request = ModelRequest(messages=[{"role": "user", "content": "test"}], capability="fast_chat", max_tokens=512)
    with pytest.raises(BudgetExceededError):
        wrapped.chat(request)
    assert inner.calls == 0
    client.app.state.config["client"]["monthly_allowance_cny"] = 1
    assert wrapped.chat(request).content == "offline only"
    assert inner.calls == 1
    assert client.app.state.kernel.storage.kv().get("provider-health:deepseek")["verification_status"] == "verified"
