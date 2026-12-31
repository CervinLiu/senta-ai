"""Senta customer deployment: FastAPI + original SDA + same-origin static frontend.

Cloud requires DATABASE_URL. SENTA_LOCAL=1 is an explicit single-process SQLite
alternative for a local installation; it is never a silent cloud fallback.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from senta.api.app import create_app
from senta.api.client import router
from senta.api.client_jobs import ClientJobService
from senta.api.hosted_models import BoundedAdapter, HostedModelBoundary, request_owner
from senta.auth.tokens import TokenService
from senta.core.config import load_config
from senta.core.errors import AuthenticationError
from senta.domain.model_call import ModelCall
from senta.storage.factory import create_storage


def _derive(seed: str, purpose: str) -> str:
    return hmac.new(seed.encode(), purpose.encode(), hashlib.sha256).hexdigest()


def customer_config():
    # 供应商密钥只从环境变量读取（DEEPSEEK_API_KEY / KIMI_API_KEY），
    # 代码与仓库中不保存任何真实凭据。未配置时对应模型能力显示为不可用，
    # 由部署方注入环境变量，或由用户在 /api-settings/ 填写自己的 Key。
    config = load_config(profile="production")
    db_url = os.getenv("DATABASE_URL", "")
    if db_url:
        config["storage"] = {"backend": "mysql", "db_url": db_url}
    elif os.getenv("SENTA_LOCAL") == "1":
        config["storage"] = {"backend": "sqlite", "db_url": os.getenv("SDA_DB_URL", "sqlite:///./data/senta.db"),
                             "object_dir": os.getenv("SDA_OBJECT_DIR", "./data/objects")}
    else:
        raise RuntimeError("云端客户服务需要持久化 DATABASE_URL，拒绝回退到临时容器磁盘")
    storage = create_storage(config)
    try:
        if hasattr(storage, "get_or_create_secret"):
            seed = storage.get_or_create_secret("senta:customer-signing-seed:v1")
        else:
            seed = storage.kv().get("senta:customer-signing-seed:v1")
            if not seed:
                seed = secrets.token_urlsafe(48)
                storage.kv().set("senta:customer-signing-seed:v1", seed)
    finally:
        if hasattr(storage, "close"):
            storage.close()
    config.setdefault("api", {}).update(api_key=_derive(seed, "deployment"), cors_origins=[], admin={"enabled": False})
    config.setdefault("auth", {}).update(token_secret=_derive(seed, "tokens"), pepper=_derive(seed, "api-pepper"))
    config.setdefault("isolation", {}).setdefault("voice", {}).update(local_enabled=False, cloud_enabled=False)
    config["isolation"]["workspace_root"] = "/tmp/senta-workspace"
    config.setdefault("models", {}).update(cache_enabled=False, fallback_order=[], persona_models=[])
    config["models"]["monthly_budget_cny"] = float(os.getenv("SENTA_MONTHLY_ALLOWANCE_CNY", "100"))
    for provider in config["models"].get("providers", []):
        if provider.get("name") in {"deepseek", "kimi"}:
            provider["timeout_seconds"] = int(os.getenv("SENTA_MODEL_TIMEOUT_SECONDS", "35"))
    config["client"] = {"monthly_allowance_cny": config["models"]["monthly_budget_cny"],
                        "daily_tasks": int(os.getenv("SENTA_DAILY_TASKS", "120"))}
    # The original limiter accepts an untrusted tenant header. Hosted guard below derives
    # identity from signed credentials and cannot be bypassed by changing that header.
    config.setdefault("server", {}).setdefault("rate_limit", {})["enabled"] = False
    return config


class AtomicTokenService(TokenService):
    """Use transactional MySQL generation advancement, retaining original token format."""
    def __init__(self, secret, storage):
        super().__init__(secret, docs=storage.docs())
        self.storage = storage

    def refresh(self, refresh_token):
        if not hasattr(self.storage, "advance_token_family"):
            return super().refresh(refresh_token)
        payload = self._verify(refresh_token)
        if payload.get("kind") != "refresh":
            raise AuthenticationError("需要 refresh 令牌")
        state = self.storage.advance_token_family(str(payload.get("fam", "")), int(payload.get("gen", 0)))
        if state != "advanced":
            raise AuthenticationError("刷新凭据已失效或被重复使用，请勿在其他设备重放旧凭据")
        # Reuse signing semantics without writing generation a second time.
        from senta.auth.tokens import TokenPair
        import time
        shared = {k: payload[k] for k in ("sub", "type", "tenant", "scopes")}
        now = int(time.time())
        access = self._sign({**shared, "kind": "access", "fam": payload["fam"], "iat": now, "exp": now + self.access_ttl})
        refresh = self._sign({**shared, "kind": "refresh", "fam": payload["fam"], "gen": int(payload["gen"]) + 1,
                              "iat": now, "exp": now + self.refresh_ttl})
        return TokenPair(access, refresh, "bearer", self.access_ttl)


def create_hosted_app(config=None, frontend_dir=None):
    config = config or customer_config()
    app = create_app(config)
    app.state.token_service = AtomicTokenService(config["auth"]["token_secret"], app.state.kernel.storage)
    app.state.client_jobs = ClientJobService(app)
    boundary = HostedModelBoundary(app)
    app.state.model_boundary = boundary
    # The public deployment has no mock/persona models, even if another route is misconfigured.
    gateway = app.state.gateway
    gateway.adapters = {name: BoundedAdapter(adapter, boundary) for name, adapter in gateway.adapters.items()
                        if name in {"deepseek", "kimi"}}
    gateway.fallback_order = [name for name in ("deepseek", "kimi") if name in gateway.adapters]
    # Only text requests may try one alternative after timeout; first charge stays unknown.
    gateway.allow_ambiguous_text_fallback = True
    app.state.provider_status = boundary.status

    # F34.3 / F31.3 / F18.3：把实际绑定与仅预留的扩展点集中登记，只登记、不改调用路径。
    # 状态一律如实：适配器已注册但未经真实供应商验证的写 configured_unverified，
    # 不能让「注册了」看起来像「验证过了」。
    from senta.framework.extensions import ExtensionRegistry
    from senta.models.roles import ModelRole, ModelRoleRegistry

    extensions = ExtensionRegistry()
    roles = ModelRoleRegistry()
    for name in gateway.adapters:
        extensions.register("model", name, status="configured_unverified",
                            contract=f"gateway.chat(adapter={name!r})", provider=name)
    role_registry = getattr(app.state, "role_registry", None)
    if role_registry is None:
        role_registry = roles
        app.state.role_registry = role_registry
    if "deepseek" in gateway.adapters:
        role_registry.bind(ModelRole.REASONING, "deepseek", provider="deepseek",
                           detail="主推理；真实链路尚未发出收费请求，状态为已配置未验证")
    for item in (app.state.registry.list_capabilities() if getattr(app.state, "registry", None) else []):
        extensions.register(
            "connector", item["connector_id"],
            status="bound" if item.get("enabled") else "disabled",
            contract=",".join(item.get("capabilities") or []),
            provider=str(item.get("provider") or ""),
        )
    extensions.register("executor", "mock", status="bound", contract="agent.MockExecutor",
                        provider="internal")
    extensions.register("executor", "human", status="reserved",
                        contract="POST /v2/plans/{id}/execute (executor=human)", provider="human")
    extensions.register("role", "reasoning", status="bound", contract="models.roles.ModelRole.REASONING")
    extensions.register("parser", "extraction", status="bound",
                        contract="conversation.extraction.Extractor")
    extensions.register("rule", "score_chain", status="bound", contract="decision.chain.DecisionEngine")
    app.state.extensions = extensions

    def record_call(record):
        owner = request_owner.get()
        record["project_id"] = record.get("project_id") or owner.get("project_id", "")
        record["tenant_id"] = record.get("tenant_id") or owner.get("tenant_id", "")
        call = ModelCall(**{k: v for k, v in record.items() if k in ModelCall.model_fields})
        app.state.kernel.docs.save("model_call", call.call_id, call.project_id or None, call.to_dict())
    gateway.on_call = record_call
    # Restore actual usage for the process-local safety belt. The database reservation
    # on each real adapter is the stronger cross-instance, restart-safe boundary.
    calls = []
    offset = 0
    while True:
        page = app.state.kernel.docs.list("model_call", limit=1000, offset=offset)
        calls.extend(page)
        if len(page) < 1000:
            break
        offset += 1000
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    gateway._tokens_today = sum(int(c.get("input_tokens", 0)) + int(c.get("output_tokens", 0))
                                for c in calls if str(c.get("created_at", "")).startswith(today))
    gateway._cost_month_cny = sum(float(c.get("cost_cny") or 0) for c in calls
                                if str(c.get("created_at", "")).startswith(today[:7]))
    app.include_router(router)

    # Independent TestWeb beta: reuse server-held provider configuration only.
    # No Core decision/gateway/job/history call is made by the beta service.
    from senta.api.beta import BetaChatService, Provider, router as beta_router
    from senta.api.ste_access import router as ste_router
    from senta.api.user_api import UserAPIService, router as user_api_router
    app.state.user_api = UserAPIService(app.state.kernel.storage, config["auth"]["token_secret"])
    gateway.account_route = lambda: app.state.user_api.core_adapter(request_owner.get())
    providers = []
    for name, adapter in gateway.adapters.items():
        inner = getattr(adapter, "inner", adapter)
        providers.append(Provider(name, inner.base_url, inner.api_key, inner.chat_model, inner.request_profile))
    app.state.beta_chat = BetaChatService(providers, daily_calls=config.get("beta", {}).get("daily_calls", 120))
    from senta.api.ste_connector import STEMCP, STEBridge
    app.state.ste_connector = STEBridge(app.state.kernel.storage, STEMCP(os.getenv("SENTA_STE_API_KEY", "")))
    app.state.beta_chat.ste = app.state.ste_connector
    app.include_router(beta_router)
    app.include_router(ste_router)
    app.include_router(user_api_router)

    def error(status, code, message):
        return JSONResponse({"ok": False, "data": None, "error": {"code": code, "message": message,
            "retryable": False, "details": {}}, "trace_id": "", "request_id": "", "api_version": "v2"}, status_code=status)

    @app.middleware("http")
    async def customer_guard(request: Request, call_next):
        path = request.url.path
        independent_beta = path.startswith("/api/beta/") or path == "/api/ste/status"
        owner = {}
        authorization = request.headers.get("authorization", "")
        if not independent_beta and authorization.lower().startswith("bearer "):
            try:
                principal = await run_in_threadpool(app.state.token_service.verify_access, authorization[7:])
                owner = {"tenant_id": principal.tenant_id, "user_id": principal.identity_id}
            except Exception:
                pass  # Original route returns a consistent controlled 401.
        is_api = path.startswith(("/api/", "/v1/", "/v2/"))
        if path.startswith(("/v1/", "/v2/")):
            operation = path[4:]
            if operation.startswith(("admin", "auth", "enrollment", "devices", "finetune", "connectors", "isolation")) or "/execute" in operation:
                return error(403, "feature_unavailable", "当前客户部署未启用管理、设备或外部执行通道。框架接口仍保留，不将模拟执行冒充真实成功。")
        if is_api and path != "/api/client/health" and not independent_beta:
            key = owner.get("tenant_id") or (request.client.host if request.client else "anonymous")
            hashed = hashlib.sha256(key.encode()).hexdigest()[:24]
            minute = int(datetime.now(timezone.utc).timestamp() // 60)
            if not await run_in_threadpool(app.state.client_jobs._consume, f"http-rate:{hashed}:{minute}", 1, 600, 65):
                return error(429, "rate_limited", "请求过于频繁，请稍后重试")
        content_length = request.headers.get("content-length", "0")
        try:
            if int(content_length) > 21 * 1024 * 1024:
                return error(413, "file_too_large", "上传文件超过20MiB上限")
            if is_api and "multipart/form-data" not in request.headers.get("content-type", "") and int(content_length) > 200000:
                return error(413, "input_too_large", "本次输入过大，请分段或作为资料文件上传")
        except ValueError:
            return error(400, "validation_error", "无效Content-Length")
        token = request_owner.set(owner)
        try:
            response = await call_next(request)
        finally:
            request_owner.reset(token)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cache-Control"] = "private, no-store" if is_api else "no-cache"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'")
        return response

    @app.on_event("shutdown")
    def shutdown():
        app.state.client_jobs.close()
        if hasattr(app.state.kernel.storage, "close"):
            app.state.kernel.storage.close()

    root = Path(frontend_dir or os.getenv("SENTA_FRONTEND_DIR") or Path(__file__).resolve().parents[3] / "frontend")
    if not (root / "index.html").is_file():
        raise RuntimeError("客户静态页面未部署；请将frontend目录与backend并排保存")
    app.mount("/", StaticFiles(directory=str(root), html=True), name="customer")
    return app
