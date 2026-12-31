"""API 契约测试（SDA-API-001；2.0.0 起单轨，D-117）：错误结构稳定 + 前端 DTO 与 OpenAPI 一致。

覆盖需求点名的最后两项测试：
- API 错误结构稳定（全端点统一六字段信封，跨 400/401/403/404/409 码族稳定）
- 前端 DTO 与 OpenAPI 一致（路由 parity + 响应字段与文档契约一致）

信封单轨口径（2.0.0，D-117 用户拍板整体迁移）：
    - 全部端点（存量 93 + isolation 27 + stream 2 + admin 预留）统一信封
      {ok,data,error,trace_id,request_id,api_version}；旧四字段信封
      {schema_version,trace_id,status,data} 与 {error:{...}} 单层形态已整体移除，
      无过渡期（无外部消费者，回滚 = revert 到 1.0.17 tag）。
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config

NEW_ENVELOPE_KEYS = {"ok", "data", "error", "trace_id", "request_id", "api_version"}
ERROR_SUB_KEYS = {"code", "message", "retryable", "details"}

# 27 个 isolation 端点 + 2 个 stream 端点（路径 → 方法集合，与需求文档逐条对齐）
EXPECTED_NEW_ROUTES = {
    ("/v1/isolation/tasks", "POST"),
    ("/v1/isolation/tasks", "GET"),
    ("/v1/isolation/tasks/{task_id}", "GET"),
    ("/v1/isolation/tasks/{task_id}/cancel", "POST"),
    ("/v1/isolation/tasks/{task_id}/finish", "POST"),
    ("/v1/isolation/tasks/{task_id}/transition", "POST"),
    ("/v1/isolation/tasks/{task_id}/workspace/files", "POST"),
    ("/v1/isolation/tasks/{task_id}/workspace/files", "GET"),
    ("/v1/isolation/tasks/{task_id}/workspace/files", "DELETE"),
    ("/v1/isolation/tasks/{task_id}/workspace", "GET"),
    ("/v1/isolation/tasks/{task_id}/snapshots/user-graph", "POST"),
    ("/v1/isolation/tasks/{task_id}/snapshots/core-context", "POST"),
    ("/v1/isolation/tasks/{task_id}/snapshots", "GET"),
    ("/v1/isolation/snapshots/{snapshot_id}", "GET"),
    ("/v1/isolation/tasks/{task_id}/profile-proposals", "POST"),
    ("/v1/isolation/profile-proposals", "GET"),
    ("/v1/isolation/profile-proposals/{proposal_id}/decide", "POST"),
    ("/v1/isolation/profile-proposals/{proposal_id}/apply", "POST"),
    ("/v1/isolation/tasks/{task_id}/classify", "POST"),
    ("/v1/isolation/tasks/{task_id}/classification", "GET"),
    ("/v1/isolation/capabilities/requests", "POST"),
    ("/v1/isolation/capabilities/grants/{grant_id}/grant", "POST"),
    ("/v1/isolation/capabilities/grants/{grant_id}/revoke", "POST"),
    ("/v1/isolation/capabilities/grants", "GET"),
    ("/v1/isolation/region/policy", "GET"),
    ("/v1/isolation/region/resolve", "POST"),
    ("/v1/isolation/region/route", "POST"),
    ("/v1/isolation/tasks/{task_id}/events", "GET"),
    ("/v1/isolation/tasks/{task_id}/events", "POST"),
}


@pytest.fixture
def client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    config["isolation"] = {"workspace_root": "/tmp/sda-test-workspace",
                           "user_header": "X-User-Id"}
    return TestClient(create_app(config))


@pytest.fixture
def alice_headers():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "t1", "X-User-Id": "alice"}


@pytest.fixture
def task_id(client, alice_headers) -> str:
    resp = client.post("/v1/isolation/tasks",
                       json={"session_id": "S-contract", "intent": "API 契约验证",
                             "project_id": "P-contract"},
                       headers=alice_headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["data"]["task_id"]


# ---------- 1 错误结构稳定（新信封） ----------

def _assert_new_error_envelope(body, status_code: int):
    assert set(body) == NEW_ENVELOPE_KEYS, f"新信封字段漂移: {sorted(body)}"
    assert body["ok"] is False and body["data"] is None
    assert isinstance(status_code, int) and 400 <= status_code < 600
    assert set(body["error"]) == ERROR_SUB_KEYS
    assert body["error"]["code"] and isinstance(body["error"]["retryable"], bool)
    assert body["trace_id"] and body["request_id"] and body["api_version"] == "v1"


def test_new_envelope_error_structure_400_validation(client, alice_headers):
    # 事件白名单校验失败 → 400（新信封）
    task = client.post("/v1/isolation/tasks",
                       json={"session_id": "S-contract", "intent": "x"},
                       headers=alice_headers).json()["data"]["task_id"]
    resp = client.post(f"/v1/isolation/tasks/{task}/events",
                       json={"type": "not.a.real.event", "payload": {}},
                       headers=alice_headers)
    assert resp.status_code == 400
    _assert_new_error_envelope(resp.json(), resp.status_code)
    assert resp.json()["error"]["code"] == "validation_error"


def test_new_envelope_error_structure_401_unauthorized(client):
    resp = client.get("/v1/isolation/tasks")
    assert resp.status_code == 401
    body = resp.json()
    assert body["ok"] is False and body["error"]["code"] == "unauthorized"


def test_new_envelope_error_structure_403_permission(client, alice_headers, task_id):
    # 越界路径触发沙箱拒绝（403）
    resp = client.post(f"/v1/isolation/tasks/{task_id}/workspace/files",
                       json={"path": "../../etc/passwd", "content": "x"},
                       headers=alice_headers)
    assert resp.status_code == 403
    _assert_new_error_envelope(resp.json(), resp.status_code)
    assert resp.json()["error"]["code"] == "permission_denied"


def test_new_envelope_error_structure_404_not_found(client, alice_headers):
    resp = client.get("/v1/isolation/tasks/T-does-not-exist", headers=alice_headers)
    assert resp.status_code == 404
    _assert_new_error_envelope(resp.json(), resp.status_code)
    assert resp.json()["error"]["code"] == "not_found"


def test_new_envelope_error_structure_409_conflict(client, alice_headers, task_id):
    # 已取消任务再 transition → 冲突（409）
    client.post(f"/v1/isolation/tasks/{task_id}/cancel",
                json={"reason": "x"}, headers=alice_headers)
    resp = client.post(f"/v1/isolation/tasks/{task_id}/transition",
                       json={"status": "running"}, headers=alice_headers)
    assert resp.status_code == 409
    _assert_new_error_envelope(resp.json(), resp.status_code)
    assert resp.json()["error"]["code"] == "conflict"


def test_new_envelope_success_structure(client, alice_headers, task_id):
    got = client.get(f"/v1/isolation/tasks/{task_id}", headers=alice_headers)
    assert got.status_code == 200
    body = got.json()
    assert set(body) == NEW_ENVELOPE_KEYS
    assert body["ok"] is True and body["error"] is None
    assert body["api_version"] == "v1"
    # 任务 DTO 四 ID 字段齐备（前端任务卡直接消费）
    for key in ("task_id", "execution_id", "workspace_id", "session_id"):
        assert body["data"][key]


# ---------- 2 错误结构稳定（存量路径，2.0.0 起同为六字段） ----------

def test_legacy_route_error_envelope_six_fields(client):
    """存量路径错误信封同为六字段（D-117 整体迁移，无家族分流）。"""
    # 401：未带 API Key
    resp = client.get("/v1/projects")
    assert resp.status_code == 401
    _assert_new_error_envelope(resp.json(), resp.status_code)
    assert resp.json()["error"]["code"] == "unauthorized"
    assert resp.headers.get("X-Trace-Id")

    # 404：资源不存在
    resp = client.get("/v1/projects/P-nope", headers={"X-API-Key": "test-key"})
    assert resp.status_code == 404
    _assert_new_error_envelope(resp.json(), resp.status_code)
    assert resp.json()["error"]["code"] == "not_found"


def test_legacy_route_success_envelope_six_fields(client):
    """存量路径成功信封同为六字段（D-117）；data 键读取方式不变。"""
    resp = client.post("/v1/projects", json={"name": "契约测试项目"},
                       headers={"X-API-Key": "test-key"})
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == NEW_ENVELOPE_KEYS
    assert body["ok"] is True and body["error"] is None
    assert body["api_version"] == "v1"
    assert body["data"]["name"] == "契约测试项目"


def test_error_sub_object_identical_across_routes(client, alice_headers):
    """新旧路径的 error 子对象结构完全一致——前端错误解析器只写一份（2.0.0 单轨后恒真，留作回归守门）。"""
    legacy = client.get("/v1/projects/P-nope",
                        headers={"X-API-Key": "test-key"}).json()["error"]
    new = client.get("/v1/isolation/tasks/T-nope",
                     headers=alice_headers).json()["error"]
    assert set(legacy) == set(new) == ERROR_SUB_KEYS
    assert legacy["code"] == new["code"] == "not_found"


# ---------- 3 前端 DTO 与 OpenAPI 一致 ----------

def test_openapi_route_parity_with_runtime(client):
    spec = client.get("/openapi.json").json()
    spec_pairs = {
        (path, method.lower())
        for path, item in spec["paths"].items()
        for method in item
        if method in ("get", "post", "put", "patch", "delete")
    }
    new_pairs = {
        (path, method.lower())
        for path, method in EXPECTED_NEW_ROUTES
    }
    missing = new_pairs - spec_pairs
    assert not missing, f"OpenAPI 缺失新端点: {sorted(missing)}"
    # 反向：OpenAPI 中不得出现运行时不存在的新端点。FastAPI 0.162 将包含
    # 路由保留为 _IncludedRouter，不再平铺 app.routes，需从其原始路由+prefix
    # 还原实际 ASGI 路径（信封巡天另逐条发真实请求）。
    runtime_pairs = set()
    app = client.app
    for included in app.routes:
        original = getattr(included, "original_router", None)
        context = getattr(included, "include_context", None)
        if original is None or context is None:
            continue
        prefix = context.prefix.rstrip("/")
        for route in original.routes:
            for method in (getattr(route, "methods", None) or []):
                if method != "HEAD":
                    runtime_pairs.add((f"{prefix}{route.path}", method.lower()))
    phantom = new_pairs - runtime_pairs
    assert not phantom, f"OpenAPI 声明了不存在的路由: {sorted(phantom)}"


def test_openapi_documents_new_envelope_fields(client):
    """OpenAPI 描述中声明新信封六字段（前端类型生成的数据源）。"""
    spec = client.get("/openapi.json").json()
    description = spec.get("info", {}).get("description", "") or ""
    # 信封契约须在 OpenAPI info 或各端点描述中可查
    blob = description + str(spec.get("paths", {}))
    for field in ("trace_id", "request_id", "api_version"):
        assert field in blob, f"OpenAPI 未见信封字段 {field}"


def test_openapi_error_codes_documented(client):
    """错误码清单在 OpenAPI 中可查（需求第五节：错误码清单）。"""
    spec = client.get("/openapi.json").json()
    blob = str(spec)
    for code in ("validation_error", "not_found", "permission_denied", "conflict",
                 "unauthorized"):
        assert code in blob, f"OpenAPI 未见错误码 {code}"


def test_api_doc_matches_runtime_envelope():
    """docs/API.md 文档契约与运行时信封一致（防文档漂移）。"""
    from pathlib import Path

    doc = Path(__file__).resolve().parents[2] / "docs" / "API.md"
    text = doc.read_text(encoding="utf-8")
    # 六字段信封须在文档中声明
    for field in ("ok", "data", "error", "trace_id", "request_id", "api_version"):
        assert re.search(rf"`{field}`", text), f"docs/API.md 缺信封字段 {field}"
    # 2.0.0 单轨：文档不得再宣称信封双轨 / 存量端点信封不变
    assert "信封双轨" not in text, "docs/API.md 仍宣称信封双轨（2.0.0 已单轨）"
    assert "信封不变" not in text, "docs/API.md 仍宣称存量端点信封不变（2.0.0 已整体迁移）"
    assert "2.0.0 起全端点单轨" in text, "docs/API.md 缺单轨声明"
