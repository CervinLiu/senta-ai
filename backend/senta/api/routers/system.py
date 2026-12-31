"""系统 API：健康检查、指标、Schema 清单。"""

from __future__ import annotations

from fastapi import APIRouter, Request

from senta.api.deps import ok

router = APIRouter()


@router.get("/health")
def health(request: Request):
    kernel = request.app.state.kernel
    migration = {}
    storage = getattr(kernel, "storage", None)
    if storage is not None and hasattr(storage, "migration_status"):
        try:
            status = storage.migration_status()
            migration = {"current_version": status["current_version"],
                         "latest_version": status["latest_version"]}
        except Exception as exc:  # 健康检查不能因迁移状态读取失败而崩
            migration = {"error": str(exc)}
    # 2.0.0（D-117/D-122）：health 迁入六字段统一信封——原裸载荷豁免提案被否决，
    # 豁免会引入第三种响应形态；Docker HEALTHCHECK 只断言 HTTP 200 不受影响。
    # GeoIP（SDA-GOV-009）：库状态入 health（available/build_epoch；无 IP 无密钥）
    geoip = getattr(request.app.state, "geoip", None)
    if geoip is not None:
        try:
            geoip_payload = geoip.metadata()
        except Exception as exc:  # 健康检查不能因库元信息读取失败而崩
            geoip_payload = {"available": False, "error": str(exc)}
    else:
        geoip_payload = {"enabled": False}
    return ok({
        "status": "ok",
        "profile": request.app.state.config.get("profile"),
        "models_enabled": request.app.state.config.get("models", {}).get("enabled", False),
        "competition": request.app.state.config.get("competition", {}).get("enabled", False),
        "projects": kernel.docs.count("project"),
        "decisions": kernel.docs.count("decision_context"),
        "audit_events": kernel.docs.count("audit_event"),
        "migration": migration,
        "geoip": geoip_payload,
    }, request)


@router.get("/metrics")
def metrics(request: Request):
    kernel = request.app.state.kernel
    model_calls = kernel.docs.list("model_call", limit=10**6)
    payload = {
        "model_calls": len(model_calls),
        "tokens_in": sum(c.get("input_tokens", 0) for c in model_calls),
        "tokens_out": sum(c.get("output_tokens", 0) for c in model_calls),
        "cache_hits": sum(1 for c in model_calls if c.get("cache_hit")),
        "degraded": sum(1 for c in model_calls if c.get("status") == "degraded"),
        "audit_events": kernel.docs.count("audit_event"),
    }
    # 部署治理指标（SDA-DEP-002）：限流与告警状态
    limiter = getattr(request.app.state, "rate_limiter", None)
    payload["rate_limit"] = ({"enabled": True, **limiter.stats()} if limiter is not None
                             else {"enabled": False})
    alerter = getattr(request.app.state, "alert_manager", None)
    if alerter is None:
        payload["alerts"] = {"enabled": False}
    else:
        payload["alerts"] = {
            "enabled": True,
            "active": [a.to_dict() for a in alerter.alerts()],
            "error_counts": alerter.error_counts(),
        }
    # GeoIP（SDA-GOV-009）：库可用性入 metrics（build_epoch；无 IP 无密钥）
    geoip = getattr(request.app.state, "geoip", None)
    if geoip is not None:
        try:
            payload["geoip"] = geoip.metadata()
        except Exception as exc:
            payload["geoip"] = {"available": False, "error": str(exc)}
    else:
        payload["geoip"] = {"enabled": False}
    storage = getattr(kernel, "storage", None)
    if storage is not None and hasattr(storage, "migration_status"):
        try:
            status = storage.migration_status()
            payload["migration"] = {"current_version": status["current_version"],
                                    "pending": status["pending"]}
        except Exception as exc:
            payload["migration"] = {"error": str(exc)}
    return ok(payload, request)
