"""FastAPI 应用工厂：中间件（request_id/trace_id/限流/错误信封）、路由挂载。"""

from __future__ import annotations

import logging
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from senta.api.routers import (
    admin,
    automations,
    auth,
    connectors,
    context_files,
    decisions,
    deliberations,
    devices,
    enrollment,
    evidence,
    execution,
    finetune,
    isolation,
    profiles,
    projects,
    stream,
    system,
    validation,
)
from senta.core.errors import RateLimitExceededError, SDAError
from senta.core.events import new_trace_id
from senta.governance.alerting import Alert, AlertManager
from senta.governance.ratelimit import RateLimiter
from senta.kernel import SdaKernel
from senta.storage.factory import create_storage
from senta.api.deps import api_version_of

logger = logging.getLogger("senta.api")

# 已知默认开发密钥：生产 Profile 出现即拒启动（SDA-SEC-001）
DEFAULT_DEV_KEYS = {"", "dev-api-key", "sda-dev-key", "dev", "test", "changeme", "devkey"}


def _locale_of(request: Request) -> str:
    """请求语言解析（SDA-I18N-001）：X-Locale 显式 > Accept-Language > 部署默认。"""
    from senta.i18n import locale_from_headers

    default = "zh-CN"
    try:
        default = request.app.state.config.get("i18n", {}).get("default_locale", "zh-CN")
    except Exception:
        pass
    return locale_from_headers(request.headers, default=default)


def _validate_production_secrets(config: dict) -> None:
    """生产部署密钥校验（SDA-SEC-001）：默认开发密钥与缺失令牌密钥必须显式失败。"""
    profile = config.get("profile", "")
    if profile != "production":
        return
    api_key = config.get("api", {}).get("api_key", "")
    if api_key in DEFAULT_DEV_KEYS:
        raise RuntimeError(
            "production Profile 拒绝默认/空缺 API Key（SDA-SEC-001）："
            "请经 SDA_API_KEY 环境变量注入真实密钥"
        )
    if not config.get("auth", {}).get("token_secret", ""):
        logger.warning(
            "production 未配置 auth.token_secret：短期令牌端点将拒服"
            "（设 SDA_AUTH_TOKEN_SECRET 开启）"
        )


def _wire_governance(app: FastAPI, config: dict) -> None:
    """部署治理装配（SDA-DEP-002）：限流器 + 错误告警管理器。"""
    server_cfg = config.get("server", {})
    rl_cfg = server_cfg.get("rate_limit", {})
    app.state.rate_limiter = RateLimiter(
        limit=int(rl_cfg.get("requests_per_minute", 120)),
        window_seconds=60.0,
    ) if rl_cfg.get("enabled") else None

    def _alert_sink(alert: Alert) -> None:
        # 告警落审计（不可删改）+ 错误日志
        try:
            app.state.kernel.audit.record(
                "ops.alert", actor="system",
                payload=alert.to_dict(),
            )
        except Exception:  # 审计不可用不能吞掉告警本身
            logger.error("告警审计落库失败: %s", alert.alert_id)
        logger.error("错误告警 %s: kind=%s count=%d 窗口%ss 阈值%d",
                     alert.alert_id, alert.kind, alert.count,
                     alert.window_seconds, alert.threshold)

    al_cfg = server_cfg.get("alerting", {})
    app.state.alert_manager = AlertManager(
        error_threshold=int(al_cfg.get("error_threshold", 10)),
        window_seconds=float(al_cfg.get("window_seconds", 60)),
        cooldown_seconds=float(al_cfg.get("cooldown_seconds", 300)),
        webhook_url=al_cfg.get("webhook_url", ""),
        sink=_alert_sink,
    ) if al_cfg.get("enabled") else None

    def _record_error(kind: str, detail: dict) -> None:
        if app.state.alert_manager is None:
            return
        try:
            app.state.alert_manager.record_error(kind, detail)
        except Exception:  # 告警通道故障不影响响应
            logger.warning("错误告警记录失败: kind=%s", kind)

    app.state.record_error = _record_error


def _record_request_error(request: Request, kind: str, detail: dict) -> None:
    recorder = getattr(request.app.state, "record_error", None)
    if recorder is not None:
        recorder(kind, detail)


_OBSERVABILITY_PATHS = ("/health", "/metrics")  # D-061：观测端点免检，监控抓取不被限流阻断


def _install_trace_middleware(app: FastAPI, config: dict) -> None:
    @app.middleware("http")
    async def trace_middleware(request: Request, call_next):
        if request.url.path.startswith("/api/beta/") or request.url.path == "/api/ste/status":
            # TestWeb beta owns ephemeral session/rate controls; do not write
            # Core audit/usage records for this explicitly non-persistent window.
            return await call_next(request)
        trace_id = request.headers.get("X-Trace-Id") or new_trace_id()
        request_id = request.headers.get("X-Request-Id") or new_trace_id()
        request.state.trace_id = trace_id
        request.state.request_id = request_id
        # 语言解析（SDA-I18N-001）：X-Locale 显式 > Accept-Language > 部署默认
        request.state.locale = _locale_of(request)
        # 限流（按租户头，缺省按客户端 IP）；观测端点豁免（D-061）
        if app.state.rate_limiter is not None and not request.url.path.endswith(
            _OBSERVABILITY_PATHS
        ):
            tenant = request.headers.get(
                config.get("api", {}).get("tenant_header", "X-Tenant-Id")
            ) or (request.client.host if request.client else "anonymous")
            verdict = app.state.rate_limiter.check(tenant)
            if not verdict.allowed:
                exc = RateLimitExceededError(
                    "请求过于频繁，请稍后重试",
                    details={"limit": verdict.limit,
                             "retry_after_seconds": verdict.retry_after_seconds},
                    message_key="error.rate_limited",
                )
                _record_request_error(request, "rate_limited", {"path": request.url.path})
                return JSONResponse(
                    status_code=429,
                    content=_error_envelope(request, exc.to_envelope()["error"]),
                    headers={"X-Trace-Id": trace_id,
                             "Retry-After": str(int(verdict.retry_after_seconds) + 1)},
                )
        started = time.monotonic()
        try:
            response = await call_next(request)
        except Exception:
            _record_request_error(request, "unhandled_exception", {"path": request.url.path})
            raise
        response.headers["X-Trace-Id"] = trace_id
        response.headers["X-Request-Id"] = request_id
        if response.status_code >= 500:
            _record_request_error(request, f"http_{response.status_code}",
                                  {"path": request.url.path, "method": request.method})
        app.state.kernel.audit.record(
            "http.request", actor="api", payload={
                "method": request.method, "path": request.url.path,
                "status": response.status_code,
                "latency_ms": int((time.monotonic() - started) * 1000),
            },
            trace_id=trace_id,
        )
        return response

    # 框架层错误（401/403/404/422 等 HTTPException 与请求校验错误）统一六字段
    # 失败信封 {ok:false, data:null, error:{code,message,retryable,details},
    # trace_id, request_id, api_version}——2.0.0（D-117）起全端点单轨，
    # 不再按路由家族分流（旧 _is_new_style_route/_wrap_error 双轨已删除）。
    # 前端错误解析器因此只需一份，不因错误来源不同而分叉（SDA-API-001）。
    _HTTP_STATUS_CODES = {
        400: "validation_error", 401: "unauthorized", 403: "permission_denied",
        404: "not_found", 409: "conflict", 422: "validation_error",
        429: "rate_limited", 503: "model_unavailable",
    }

    def _error_envelope(request: Request, error: dict) -> dict:
        """失败信封唯一定义点（六字段单轨）：error 子对象恒为四字段。"""
        return {
            "ok": False,
            "data": None,
            "error": error,
            "trace_id": getattr(request.state, "trace_id", ""),
            "request_id": getattr(request.state, "request_id", ""),
            "api_version": api_version_of(request),
        }

    @app.exception_handler(SDAError)
    async def sda_error_handler(request: Request, exc: SDAError):
        status_map = {
            "validation_error": 400,
            "not_found": 404,
            "conflict": 409,
            "permission_denied": 403,
            "high_risk_blocked": 403,
            "budget_exceeded": 429,
            "rate_limited": 429,
            "model_unavailable": 503,
            "device_unavailable": 503,
            "unauthorized": 401,
            "insufficient_scope": 403,
            "enrollment_state": 409,
        }
        if exc.code == "rate_limited":
            _record_request_error(request, "rate_limited", {"path": request.url.path})
        # 错误 details 出口脱敏（SDA-SEC-001）：密钥/令牌/签名不得随错误外泄
        locale = getattr(request.state, "locale", None) or _locale_of(request)
        envelope = exc.to_envelope(locale)
        try:
            from senta.auth.redaction import redact_mapping

            envelope = redact_mapping(envelope)
        except Exception:  # 脱敏故障不得吞掉错误本身
            logger.warning("错误信封脱敏失败: code=%s", exc.code)
        return JSONResponse(
            status_code=status_map.get(exc.code, 400),
            content=_error_envelope(request, envelope["error"]),
            headers={"X-Trace-Id": getattr(request.state, "trace_id", "")},
        )

    @app.exception_handler(HTTPException)
    async def http_error_handler(request: Request, exc: HTTPException):
        code = _HTTP_STATUS_CODES.get(exc.status_code, "http_error")
        detail = exc.detail
        if isinstance(detail, dict) and "error" in detail:
            err = detail["error"]
            code = err.get("code", code)
            message = err.get("message", "")
            retryable = bool(err.get("retryable", False))
            details = err.get("details", {}) or {}
        else:
            message = str(detail)
            retryable = False
            details = {}
        return JSONResponse(
            status_code=exc.status_code,
            content=_error_envelope(request, {
                "code": code, "message": message,
                "retryable": retryable, "details": details,
            }),
            headers={"X-Trace-Id": getattr(request.state, "trace_id", "")},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError):
        errors = []
        for err in exc.errors():
            errors.append({
                "loc": [str(p) for p in err.get("loc", [])],
                "msg": str(err.get("msg", "")),
                "type": str(err.get("type", "")),
            })
        return JSONResponse(
            status_code=422,
            content=_error_envelope(request, {
                "code": "validation_error", "message": "请求参数校验失败",
                "retryable": False, "details": {"errors": errors},
            }),
            headers={"X-Trace-Id": getattr(request.state, "trace_id", "")},
        )


def create_app(config: dict | None = None) -> FastAPI:
    if config is None:
        from senta.core.config import load_config

        config = load_config()
    app = FastAPI(title="Senta D Agent (SDA) 2.0", version="2.0.0",
                  description=(
                      "FromAlpha Studio · 万物皆为选择，选择决定万物\n\n"
                      "## 响应信封\n\n"
                      "**2.0.0 起全端点统一六字段信封（破坏性变更，D-117）**："
                      "`{ok, data, error, trace_id, request_id, api_version}`；"
                      "成功 `ok=true/error=null`，失败 `ok=false/data=null`，"
                      "error 子对象恒为 `{code, message, retryable, details}`。\n\n"
                      "迁移说明：1.x 旧信封 `{schema_version, trace_id, status, data}` "
                      "已整体移除（无过渡期），按 `data` 键读取的客户端不受影响；"
                      "信封世代演进走 `api_version` 字段（当前恒 `v1`），URL 前缀 "
                      "`/v1` 不变。\n\n"
                      "## 错误码清单\n\n"
                      "validation_error(400) / unauthorized(401) / permission_denied(403) / "
                      "not_found(404) / conflict(409) / rate_limited(429) / "
                      "model_unavailable(503) / high_risk_blocked(403) / "
                      "insufficient_scope(403) / enrollment_state(409)。\n\n"
                      "## 流式（SSE）\n\n"
                      "`GET /v1/isolation/tasks/{task_id}/events`：text/event-stream，"
                      "断线重连带 `Last-Event-ID` 头或 `?since_sequence=`，"
                      "只补发不重执行；16 类事件白名单见 "
                      "`POST /v1/isolation/tasks/{task_id}/events` 的校验 details。\n\n"
                      "## 数据来源署名\n\n"
                      "区域路由的 IP 地理定位使用 MaxMind GeoLite2-Country 数据库"
                      "（maxminddb 纯读取器）；本产品含 MaxMind GeoLite2 数据。"
                      "IP 仅作路由参考，非身份证明；库缺失/损坏即不猜（unknown）。"
                  ))
    app.state.config = config
    app.state.kernel = SdaKernel(config=config, storage=create_storage(config))

    # 模型网关（回调把 ModelCall 落库）
    from senta.models.factory import build_gateway

    def _record_model_call(record: dict) -> None:
        from senta.domain.model_call import ModelCall

        kernel = app.state.kernel
        call = ModelCall(**{k: v for k, v in record.items() if k in ModelCall.model_fields})
        kernel.docs.save("model_call", call.call_id, None, call.to_dict())

    app.state.gateway = build_gateway(config, on_call=_record_model_call)

    # F31.3：角色注册表在基础应用就位，托管应用复用同一个实例后再补绑定。
    # 未绑定的角色一律如实出现在 missing 里，不静默替代成默认模型。
    from senta.models.roles import ModelRoleRegistry

    app.state.role_registry = ModelRoleRegistry()

    # 群体决策审议编排器（多模型/多线程/多身份）
    from senta.deliberation import DeliberationOrchestrator

    app.state.orchestrator = DeliberationOrchestrator(app.state.kernel, app.state.gateway)

    # 用户画像服务（五类分层 + 营销授权门禁）
    from senta.conversation import ProfileService

    app.state.profile_service = ProfileService(app.state.kernel)

    # 隔离体系（1.0.17，SDA-ISO-001/002/003）：任务运行时 + 投影 + 沙箱
    from senta.isolation import TaskRuntimeService, ProjectionService
    from senta.isolation.sandbox import policy_from_config
    from senta.isolation.classify import TaskClassifier
    from senta.isolation.policy import CapabilityBroker, ClassificationService, PolicyEngine

    iso_cfg = config.get("isolation", {})
    app.state.task_runtime = TaskRuntimeService(
        app.state.kernel.docs, app.state.kernel.audit,
        workspace_root=iso_cfg.get("workspace_root", "data/workspace"),
        policy=policy_from_config(iso_cfg.get("sandbox", {})),
    )
    app.state.projection = ProjectionService(app.state.kernel.docs, app.state.kernel.audit)
    app.state.classifier = TaskClassifier()
    app.state.policy_engine = PolicyEngine()
    app.state.classification = ClassificationService(app.state.kernel.docs, app.state.kernel.audit)
    app.state.capability_broker = CapabilityBroker(app.state.kernel.docs, app.state.kernel.audit)
    # 区域模型路由（SDA-GOV-008）：IP 只作参考，不猜区域，审计不含原始 IP/密钥
    from senta.isolation.region import (
        NetworkPolicy,
        RegionResolver,
        RegionalModelRouter,
        RegionAuditLog,
    )

    region_cfg = iso_cfg.get("region_policy", {}) or {}
    app.state.region_policy = NetworkPolicy(**{
        k: v for k, v in region_cfg.items()
        if k in NetworkPolicy.model_fields
    })
    # GeoIP（SDA-GOV-009，2.0.0）：库可用才注入 geo_lookup；库缺失/损坏 =
    # 不猜（unknown → 安全默认），与 1.0.17 无库行为完全一致
    from senta.isolation.geoip import MaxMindGeoLookup

    geo_cfg = iso_cfg.get("geoip", {}) or {}
    app.state.geoip = None
    geo_lookup = None
    if geo_cfg.get("db_path"):
        geo_lookup_obj = MaxMindGeoLookup(geo_cfg["db_path"])
        if geo_lookup_obj.available:
            geo_lookup = geo_lookup_obj.lookup
            app.state.geoip = geo_lookup_obj
            logger.info("GeoIP 库已装配: %s（IP 仅作路由参考，非身份依据）",
                        geo_cfg["db_path"])
        else:
            logger.warning("GeoIP 库不可用（%s）：IP 信号不产出区域，按 unknown 处理",
                           geo_lookup_obj.last_error)
    app.state.region_resolver = RegionResolver(geo_lookup=geo_lookup)
    app.state.regional_router = RegionalModelRouter(
        model_regions=config.get("models", {}).get("regions", {}) or {},
        policy=app.state.region_policy,
    )
    app.state.region_audit = RegionAuditLog(app.state.kernel.docs, app.state.kernel.audit)
    # 流式事件库（SDA-STREAM-001）：执行与事件分离，重放不重执行
    from senta.streaming.events import EventStore

    app.state.event_store = EventStore(app.state.kernel.docs, app.state.kernel.audit)

    # 语音输入管线（SDA-VOICE-001/002）：本地 faster-whisper 通道默认注册；
    # 云端通道按区域选供应商（2.0.0 SDA-VOICE-002）：豆包（大陆/港澳台）、
    # Gemini（海外），密钥缺失不注册 + info 日志说明；网关中立骨架
    # cloud-gateway 不限区域兜底。联调接入点 = 密钥注入后自动生效。
    from senta.voice.cloud import (
        DEFAULT_DOUBAO_ENDPOINT,
        DEFAULT_GEMINI_MODEL,
        DoubaoVoiceProvider,
        GeminiVoiceProvider,
    )
    from senta.voice.pipeline import VoicePipeline
    from senta.voice.providers import GatewayVoiceProvider, WhisperVoiceProvider
    from senta.voice.router import ChannelConfig, VoiceRouter

    voice_cfg = iso_cfg.get("voice", {}) or {}
    voice_router = VoiceRouter()
    local_voice_provider = None
    if voice_cfg.get("local_enabled", True):
        local_voice_provider = WhisperVoiceProvider()
        voice_router.register(ChannelConfig(
            name="local-faster-whisper", kind="local",
            provider=local_voice_provider,
        ))
    if voice_cfg.get("cloud_enabled", False):
        providers_cfg = voice_cfg.get("providers", {}) or {}
        doubao_cfg = providers_cfg.get("doubao", {}) or {}
        gemini_cfg = providers_cfg.get("gemini", {}) or {}
        cloud_quality = {"supports_fuzzy": True, "supports_proper_nouns": True,
                         "supports_mixed": True}
        if doubao_cfg.get("app_id") and doubao_cfg.get("access_token"):
            voice_router.register(ChannelConfig(
                name="cloud-doubao", kind="cloud",
                provider=DoubaoVoiceProvider(
                    app_id=str(doubao_cfg["app_id"]),
                    access_token=str(doubao_cfg["access_token"]),
                    cluster=str(doubao_cfg.get("cluster", "")),
                    endpoint=str(doubao_cfg.get("endpoint") or DEFAULT_DOUBAO_ENDPOINT),
                    resource_id=str(doubao_cfg.get("resource_id")
                                    or "volc.bigasr.auc"),
                ),
                regions=("mainland_cn", "hong_kong_macau_tw"),
                **cloud_quality,
            ))
        else:
            logger.info("云语音通道 cloud-doubao 未注册：app_id/access_token 缺失"
                        "（协议预留，密钥注入即生效，本轮无真实联调数据）")
        if gemini_cfg.get("api_key"):
            voice_router.register(ChannelConfig(
                name="cloud-gemini", kind="cloud",
                provider=GeminiVoiceProvider(
                    api_key=str(gemini_cfg["api_key"]),
                    model=str(gemini_cfg.get("model") or DEFAULT_GEMINI_MODEL),
                ),
                regions=("oversea",),
                **cloud_quality,
            ))
        else:
            logger.info("云语音通道 cloud-gemini 未注册：api_key 缺失"
                        "（协议预留，密钥注入即生效，本轮无真实联调数据）")
        # 网关中立骨架：不限区域，区域无匹配供应商时兜底（供应商不可见）
        voice_router.register(ChannelConfig(
            name="cloud-gateway", kind="cloud",
            provider=GatewayVoiceProvider(app.state.gateway),
            **cloud_quality,
        ))
    app.state.voice_router = voice_router
    app.state.voice_pipeline = VoicePipeline(provider=local_voice_provider)

    # 微调服务（数据集管理 + 任务生命周期；1.0 只注册 Mock 供应商，D-064/D-065）
    from senta.finetune import DatasetManager, JobManager, MockFineTuneProvider

    app.state.dataset_manager = DatasetManager(app.state.kernel.docs)
    job_manager = JobManager(app.state.kernel)
    ft_cfg = config.get("finetune", {})
    if ft_cfg.get("fail_after"):
        job_manager.register_provider(
            MockFineTuneProvider(fail_after=int(ft_cfg["fail_after"]))
        )
    app.state.job_manager = job_manager

    # 连接器与自动化
    from senta.automation import AutomationScheduler
    from senta.connectors import ToolInvoker, build_default_registry

    registry, notifier, hardware = build_default_registry()
    app.state.registry = registry
    app.state.notifier = notifier
    competition = config.get("competition", {}).get("enabled", False)
    app.state.invoker = ToolInvoker(
        registry, external_execution_allowed=not competition
    )
    # 2026-11-07（F30.5）：此前 build_default_registry 返回的 notifier 被丢弃，
    # 触发 notify 动作恒报 notifier_not_configured/unavailable。这里把连接器
    # 适配为 scheduler 约定的 (name, payload) -> None，并保留「调用 ≠ 送达」语义：
    # connector 自身返回 delivered=False/mock=True，triggers.py 也只记 notifier_called。
    def _notify_channel(name: str, payload: dict) -> None:
        notifier({"channel": "console", "message": name, "context": payload})

    app.state.scheduler = AutomationScheduler(app.state.kernel, notifier=_notify_channel)

    # 硬件设备桥（SDA-CON-003）：默认注册三台模拟设备，比赛映射由 CMP-004 增删
    from senta.connectors.hardware import (
        HardwareBridge,
        MockHardwareConnector,
        default_mock_devices,
    )

    hardware_connector = MockHardwareConnector()
    for device in default_mock_devices():
        hardware_connector.add_device(device)
    app.state.hardware = HardwareBridge(
        app.state.kernel, registry, app.state.invoker, hardware_connector
    )

    # ---------- 安全认证层（SDA-SEC-001）：密钥/令牌/设备签名/失败限速/脱敏 ----------
    from senta.auth import (
        ApiKeyManager,
        DeviceSignatureVerifier,
        FailedAuthLimiter,
        TokenService,
    )

    auth_cfg = config.get("auth", {})
    app.state.key_manager = ApiKeyManager(
        app.state.kernel.docs,
        pepper=auth_cfg.get("pepper", ""),
        environment="production" if config.get("profile") == "production" else "dev",
    )
    app.state.device_verifier = DeviceSignatureVerifier(
        window_seconds=int(auth_cfg.get("device_timestamp_window_seconds", 300)),
    )
    app.state.failed_auth_limiter = FailedAuthLimiter(
        threshold=int(auth_cfg.get("auth_failure_threshold", 5)),
        window_seconds=float(auth_cfg.get("auth_failure_window_seconds", 300)),
        lock_seconds=float(auth_cfg.get("auth_lock_seconds", 900)),
    )
    token_secret = auth_cfg.get("token_secret", "")
    app.state.token_service = TokenService(token_secret, docs=app.state.kernel.docs) \
        if token_secret else None

    # 设备入网服务（SDA-SEC-002）
    from senta.enrollment import EnrollmentService

    app.state.enrollment = EnrollmentService(
        app.state.kernel, bridge=app.state.hardware,
        verifier=app.state.device_verifier,
    )
    # 管理面休眠预留（SDA-SEC-003，2.0.0）：放权开关仅部署侧，默认关。
    # 休眠态由 admin_gate 依赖把关（403 admin_dormant），不依赖 scope 缺失。
    admin_cfg = config.get("api", {}).get("admin", {}) or {}
    app.state.admin_enabled = bool(admin_cfg.get("enabled", False))
    if app.state.admin_enabled:
        logger.warning(
            "管理面已放权（api.admin.enabled=true）：/v1/admin/* 12 端点对持"
            "对应 admin scope 的主体开放——请确认这是有意的部署决策"
            + ("（production Profile！）" if config.get("profile") == "production" else "")
        )
    _validate_production_secrets(config)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.get("api", {}).get("cors_origins", ["*"]),
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ---------- 部署治理（SDA-DEP-002）：限流 + 错误告警 ----------
    _wire_governance(app, config)
    _install_trace_middleware(app, config)

    # 认证/入网路由（SDA-SEC-001/002，1.0.16）：
    #   auth.token_router / auth.refresh_router / auth.key_router —— 令牌与密钥管理面
    #   enrollment.router —— 入网申请面（/v1/enrollment/...）
    #   enrollment.device_ops / enrollment.heartbeat_ops —— 设备凭据面（/v1/devices/...）
    # 管理面预留（SDA-SEC-003，2.0.0）：admin.router 始终注册，休眠由 admin_gate 把关
    routers = (projects.router, evidence.router, decisions.router,
               execution.router, connectors.router, automations.router,
               context_files.router, deliberations.router, profiles.router,
               finetune.router, devices.router, system.router,
               auth.token_router, auth.refresh_router, auth.key_router,
               enrollment.router, enrollment.device_ops, enrollment.heartbeat_ops,
               validation.router, isolation.router, stream.router, admin.router)
    # /v1 保持既有客户端兼容；/v2 是同一实现与同一六字段信封的版本化入口。
    # 部署若配置了额外前缀也保留，不因升级移除运行中的反向代理路径。
    prefixes = dict.fromkeys(("/v1", "/v2", config.get("api", {}).get("prefix", "/v1")))
    for prefix in prefixes:
        for router in routers:
            app.include_router(router, prefix=prefix)

    return app


# uvicorn 工厂模式启动（无导入副作用，推荐）：
#   uvicorn --factory senta.api.app:create_app
# 或使用 CLI：senta serve --profile dev
