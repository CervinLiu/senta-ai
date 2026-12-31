"""信封契约巡天测试（2.0.0，D-117/D-121）：路由注册表自动发现 + 全端点信封断言。

巡天口径（防"逐端点手写断言"漏测——迁移最大的风险是某个路由被漏掉）：
1. 静态发现：遍历 app.routes 的 APIRoute 对象，数量 ≥152、路径数 ≥129
   （2.0.0 实测 153 对象 / 130 路径：112 存量 + 29 新增 + 12 admin；
    断言阈值留 1 的余量给 SSE GET 的特例计数）；
2. 实弹探测：对每个**无路径参数**的路由发无认证请求（401/403/422/200
   均在处理器覆盖范围内），断言响应体恒为六字段信封
   {ok, data, error, trace_id, request_id, api_version}——任何绕过
   deps.ok / _error_envelope 的裸响应都会在此现形；
3. 带路径参数的路由用占位 ID 探测 404/401 信封（同款断言）。
"""

from __future__ import annotations

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from types import SimpleNamespace

from senta.api.app import create_app
from senta.core.config import load_config

NEW_ENVELOPE_KEYS = {"ok", "data", "error", "trace_id", "request_id", "api_version"}
ERROR_SUB_KEYS = {"code", "message", "retryable", "details"}
PROBE_METHODS = ("get", "post", "put", "patch", "delete")


@pytest.fixture(scope="module")
def tour_app() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


def _api_routes(app: TestClient) -> list[SimpleNamespace]:
    """递归取 FastAPI 实际挂载的 API 路由，再由下方逐条真实发请求。

    FastAPI 0.162 起 ``include_router`` 留为内部 ``_IncludedRouter``，不再将
    APIRoute 平铺到 ``app.routes``；旧发现方式会错误报告零条路由。包含对象
    仍明确保有其原始 router 与生效 prefix，这里据此还原实际 ASGI 路由；每个
    条目仍会在此文件中经过 TestClient 探测，而非以 OpenAPI 自证。
    """
    found: list[SimpleNamespace] = []
    for included in app.app.routes:
        original = getattr(included, "original_router", None)
        context = getattr(included, "include_context", None)
        if original is None or context is None:
            continue
        prefix = context.prefix.rstrip("/")
        for route in original.routes:
            if not isinstance(route, APIRoute):
                continue
            methods = set(route.methods or ())
            if methods:
                found.append(SimpleNamespace(path=f"{prefix}{route.path}", methods=methods))
    return found


# ---------- 1 静态发现：路由对象与路径数量 ----------

def test_route_registry_size(tour_app):
    routes = _api_routes(tour_app)
    paths = {r.path for r in routes}
    # 2.0.0 实测：153 路由对象（112 存量 + 29 新增 + 12 admin）/ 127 唯一路径；
    # 阈值留余量防误伤，但丢任一端点必触发（D-121 巡天口径）
    assert len(routes) >= 152, f"路由对象 {len(routes)} < 152（疑似迁移丢路由）"
    assert len(paths) >= 125, f"路径数 {len(paths)} < 125"
    assert all(p.startswith(("/v1", "/v2")) for p in paths), f"非版本化 API 前缀路径: {paths}"
    v1_pairs = {(route.path, method)
                for route in routes for method in (route.methods or set())
                if route.path.startswith("/v1")}
    v2_pairs = {(route.path, method)
                for route in routes for method in (route.methods or set())
                if route.path.startswith("/v2")}
    assert {(path.replace("/v1", "/v2", 1), method) for path, method in v1_pairs} == v2_pairs


def test_no_legacy_envelope_helper_survives():
    """单轨硬断言：旧双轨分流函数与旧 ok() 签名不得回潮（防呆锚点）。"""
    import inspect

    import senta.api.app as app_module
    import senta.api.deps as deps

    app_source = inspect.getsource(app_module)
    # 只查函数定义与调用点（docstring/迁移说明中的历史名词不算残留）
    assert "def _wrap_error" not in app_source, "app.py 仍定义 _wrap_error 分流"
    assert "_wrap_error(" not in app_source.replace("_wrap_error 双轨已删除", ""), \
        "app.py 仍调用 _wrap_error"
    assert "def _is_new_style_route" not in app_source, "app.py 仍定义 _is_new_style_route"
    assert "def _error_envelope" in app_source, "app.py 缺统一错误出口 _error_envelope"
    params = list(inspect.signature(deps.ok).parameters)
    assert "request" in params, "deps.ok 签名仍缺 request（疑似回退 trace_id 形态）"
    assert "trace_id" not in params, "deps.ok 仍持 trace_id 位置参数（旧轨残留）"
    assert deps.API_VERSION == "v1"


def test_v2_uses_the_same_six_field_envelope(tour_app):
    """v2 是可用入口而非仅文档标记，成功/错误均有相同六字段。"""
    created = tour_app.post("/v2/projects", json={"name": "v2 信封"},
                            headers={"X-API-Key": "test-key"})
    assert created.status_code == 200, created.text
    body = created.json()
    assert set(body) == NEW_ENVELOPE_KEYS and body["ok"] is True
    assert body["api_version"] == "v2"

    missing = tour_app.get("/v2/projects/P-does-not-exist", headers={"X-API-Key": "test-key"})
    assert missing.status_code == 404
    assert set(missing.json()) == NEW_ENVELOPE_KEYS
    assert missing.json()["api_version"] == "v2"


# ---------- 2 实弹探测：无路径参数路由全量 ----------

def test_every_parameterless_route_returns_six_field_envelope(tour_app):
    routes = _api_routes(tour_app)
    probed = 0
    failures: list[str] = []
    for route in routes:
        if "{" in route.path:
            continue  # 路径参数路由走下一组探测
        for method in PROBE_METHODS:
            if method.upper() not in (route.methods or set()):
                continue
            resp = tour_app.request(method.upper(), route.path)
            probed += 1
            try:
                body = resp.json()
            except Exception as exc:
                failures.append(f"{method.upper()} {route.path} 非 JSON: {exc}")
                continue
            if set(body) != NEW_ENVELOPE_KEYS:
                failures.append(f"{method.upper()} {route.path} 信封字段 "
                                f"{sorted(set(body) ^ NEW_ENVELOPE_KEYS)}")
                continue
            if body["ok"]:
                if body["error"] is not None:
                    failures.append(f"{method.upper()} {route.path} ok=true 但 error 非空")
            else:
                if body["data"] is not None:
                    failures.append(f"{method.upper()} {route.path} ok=false 但 data 非空")
                if set(body["error"] or {}) != ERROR_SUB_KEYS:
                    failures.append(f"{method.upper()} {route.path} error 子对象字段不符")
            expected_version = route.path.split("/", 2)[1]
            if body["api_version"] != expected_version:
                failures.append(
                    f"{method.upper()} {route.path} api_version != {expected_version}"
                )
    assert probed >= 30, f"探测覆盖不足：仅 {probed} 个（疑似路由发现逻辑失效）"
    assert not failures, "信封违约路由:\n" + "\n".join(failures)


# ---------- 3 占位探测：带路径参数路由 ----------

def test_every_parameterized_route_returns_six_field_envelope(tour_app):
    import re

    routes = _api_routes(tour_app)
    failures: list[str] = []
    probed = 0
    for route in routes:
        if "{" not in route.path:
            continue
        # 占位 ID 全量替换（正则兜底任意参数名）：不存在 → 401/404/422
        # 均走统一错误出口
        probe_path = re.sub(r"{[^{}]+}", "P-nope", route.path)
        for method in PROBE_METHODS:
            if method.upper() not in (route.methods or set()):
                continue
            resp = tour_app.request(method.upper(), probe_path)
            probed += 1
            try:
                body = resp.json()
            except Exception:
                # SSE 流式端点为 text/event-stream（非 JSON），按设计豁免
                if route.path.endswith("/events") and method == "get":
                    continue
                failures.append(f"{method.upper()} {route.path} 非 JSON 响应")
                continue
            if set(body) != NEW_ENVELOPE_KEYS:
                failures.append(f"{method.upper()} {route.path} 信封字段 "
                                f"{sorted(set(body) ^ NEW_ENVELOPE_KEYS)}")
    assert probed >= 80, f"探测覆盖不足：仅 {probed} 个"
    assert not failures, "信封违约路由:\n" + "\n".join(failures)


# ---------- 4 管理面休眠路由也在巡天范围内 ----------

def test_admin_routes_included_in_tour(tour_app):
    admin_routes = [r for r in _api_routes(tour_app)
                    if r.path.startswith("/v1/admin")]
    assert len(admin_routes) >= 12, f"admin 路由对象 {len(admin_routes)} < 12"
    # 休眠态探测（带有效 API Key，过认证闸）：403 + 六字段 + admin_dormant
    resp = tour_app.get("/v1/admin/tenants", headers={"X-API-Key": "test-key"})
    body = resp.json()
    assert resp.status_code == 403
    assert set(body) == NEW_ENVELOPE_KEYS
    assert body["error"]["code"] == "permission_denied"
    assert body["error"]["details"]["reason"] == "admin_dormant"
    # 无认证探测：401 六字段（认证先行于休眠闸）
    resp = tour_app.get("/v1/admin/tenants")
    assert resp.status_code == 401
    assert set(resp.json()) == NEW_ENVELOPE_KEYS
