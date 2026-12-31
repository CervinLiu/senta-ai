"""Customer API. Signed identity and tenant ownership are mandatory.

A customer can enter without an account (anonymous credential), or sign in with one of
three modes implemented in ``senta.auth.login_modes``:

* local  — the device check code is both login and password, bound to that device;
* email  — email + password registers and signs in (no verification service yet);
* guest  — a beta invite code (max 20, separate roster) signs in as a guest.

Loss of the local refresh credential can be recovered by signing in again; the data
itself is persisted per tenant, never discarded when the app is deleted.
"""
from __future__ import annotations

import hashlib
import secrets
import time
from dataclasses import asdict
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from senta.api.deps import ensure_project_tenant, get_principal, ok
from senta.auth.identities import IdentityType, Principal, SCOPE_READ, SCOPE_WRITE
from senta.core.errors import AuthenticationError, ValidationError, PermissionDeniedError
from senta.domain.context import DecisionContext

router = APIRouter(prefix="/api/client")


_ALLOWED_LOCALES = {"zh-CN", "zh-TW", "en", "en-US", "ja", "ja-JP"}
_ALLOWED_CHANNELS = {"rational", "emotional"}
_ALLOWED_REASONING_EFFORTS = {"low", "high"}


def customer_principal(request: Request):
    authorization = request.headers.get("Authorization", "")
    # This is a direct helper invocation, not FastAPI dependency injection. Passing
    # x_api_key explicitly avoids Header(default="") being treated as a truthy value.
    # Client tokens deliberately cannot use deployment/admin API-key authority.
    principal = get_principal(request, x_api_key="", authorization=authorization)
    if not principal.has_scope(SCOPE_READ):
        raise PermissionDeniedError("当前会话没有读取权限")
    if set(principal.scopes) - {SCOPE_READ, SCOPE_WRITE}:
        raise PermissionDeniedError("客户会话仅允许读写范围")
    return principal


def _provider_health(app, name: str) -> dict[str, Any]:
    """Read hosted verification state without ever inspecting a provider key.

    The hosted wrapper owns the current-key-fingerprint comparison. If it is absent,
    a persisted record alone is not sufficient to claim that a replaced key is live.
    """
    resolver = getattr(app.state, "provider_status", None)
    status: dict[str, Any] | None = None
    if callable(resolver):
        try:
            value = resolver(name)
            if isinstance(value, dict):
                status = dict(value)
        except Exception:
            status = None
    elif isinstance(resolver, dict):
        value = resolver.get(name)
        if isinstance(value, dict):
            status = dict(value)
    if status is None:
        try:
            persisted = app.state.kernel.storage.kv().get(f"provider-health:{name}")
            if isinstance(persisted, dict):
                status = dict(persisted)
                # No direct adapter key access here. Without the hosted verifier, old
                # persisted evidence is useful diagnostics but not live confirmation.
                status["current_key_checked"] = False
        except Exception:
            status = None
    if status is None:
        return {"verification_status": "unavailable", "current_key_checked": False}
    if not status.get("current_key_checked", callable(resolver)):
        status["verification_status"] = "configured_not_yet_verified"
    return status


def capabilities(request: Request) -> dict:
    app = request.app
    gateway = app.state.gateway
    models: dict[str, str] = {}
    model_details: dict[str, dict[str, Any]] = {}
    for name in ("deepseek", "kimi"):
        if name not in gateway.adapters:
            models[name] = "unavailable"
            model_details[name] = {"verification_status": "unavailable"}
            continue
        health = _provider_health(app, name)
        verification = str(health.get("verification_status") or "configured_not_yet_verified")
        if verification not in {"verified", "authentication_failed", "unavailable", "configured_not_yet_verified"}:
            verification = "configured_not_yet_verified"
        models[name] = verification
        # Fingerprint values are server diagnostics, never customer API data.
        model_details[name] = {
            key: health[key] for key in ("verification_status", "last_checked", "model", "current_key_checked", "verification_expired")
            if key in health
        }
    verified = {name for name, value in models.items() if value == "verified"}
    return {
        "models": models,
        "model_details": model_details,
        "chat": "verified" if "deepseek" in verified else "unavailable",
        "deep_review": "verified" if {"deepseek", "kimi"} <= verified else "unavailable",
        "voice": {"status": "unavailable", "reason": "豆包未完成配置/认证；本地语音模型未安装。当前使用文字输入。"},
        "doubao": "not_configured", "glm": "not_configured", "geoip": "not_configured",
        "storage": app.state.config.get("storage", {}).get("backend", "memory"),
        "execution": "manual_plans_and_explicitly_labeled_mock_only",
        "automation": "manual_tick_requires_running_server_not_persistent_schedule",
        "privacy": "anonymous_default_stable_identifier_recovery_optional",
        # 2026-11-08：如实区分「真实模型语言层」与「不依赖模型的决策主线」。
        # 此前只暴露 chat/deep_review=unavailable，易被误读为整条主线不可用；
        # 规则判断与导出分享本就不经过模型，单独声明为可用，不伪造 verified。
        "rule_engine": {"status": "available",
                        "note": "规则评分、多角色审议编排、情景推演、版本与复盘不依赖真实模型验证。"},
        "sharing": {"status": "available", "formats": ["json", "markdown", "brief"],
                    "note": "决策报告、档案导出与导入接续不依赖真实模型验证。"},
        "account_recovery": {
            "status": "available", "modes": ["local", "email", "guest"],
            "note": ("三种登录方式并存：本机校验码（设备绑定，换机不可用）、邮箱+密码（未接验证码服务，"
                     "注册即用）、内测码（游客，独立名单上限 20）。账号只做凭据校验，数据仍按租户持久化。"),
        },
        # 新增/变更能力的前端接线状态：区分「已接页面 / 仅接口 / 未启用」，
        # 避免把接口存在说成页面可用。
        "ui_coverage": {
            "note": "wired=页面可操作；api_only=接口可用但无独立界面；disabled=当前关闭",
            "items": {
                "decision_switch": "wired",
                "stale_result_after_save": "wired",
                "constraint_numeric_threshold": "wired",
                "deliberation_consensus_and_dissent": "wired",
                "profile_confirmed_usage": "wired",
                "cross_tenant_automation_target_check": "api_only",
                "project_backup_restore": "api_only",
                "decision_import_full_associations": "api_only",
                "scenario_relative_changes": "api_only",
                "voice_input": "disabled",
            },
        },
        "account": {
            "status": "available",
            "modes": {
                "local": "本机校验码同时作为账号与密码，并绑定设备指纹；换设备无法登录。",
                "email": "邮箱 + 密码直接注册并登录（未购买验证码服务，不做邮箱验证）。",
                "guest": "内测码登录按游客处理，随机生成、上限 20 个，单独名单保存。",
            },
        },
        "files": {"max_bytes": 20 * 1024 * 1024, "text": True, "pdf": True, "docx": True,
                  "images": "ocr_if_available", "audio": "raw_only_transcription_unavailable"},
        "budget": {"monthly_allowance_cny": app.state.config.get("client", {}).get("monthly_allowance_cny", 100),
                   "daily_tasks_per_workspace": app.state.config.get("client", {}).get("daily_tasks", 120),
                   "semantics": "reserve_then_settle_known_usage_keep_unknown_charges"},
    }


@router.get("/health")
def health(request: Request):
    from senta import __version__
    caps = capabilities(request)
    return ok({"service": "Senta SDA", "status": "ok", "api": "v2", "version": __version__,
               "live_models_verified": any(value == "verified" for value in caps["models"].values())}, request)


@router.post("/bootstrap")
def bootstrap(request: Request, body: dict | None = None):
    hour = int(time.time() // 3600)
    remote = request.client.host if request.client else "proxy"
    remote_hash = hashlib.sha256(remote.encode()).hexdigest()[:20]
    if not request.app.state.client_jobs._consume(f"bootstrap:{remote_hash}:{hour}", 1, 200, 3700):
        raise PermissionDeniedError("匿名会话创建过于频繁，请稍后重试")
    service = request.app.state.token_service
    if service is None:
        raise AuthenticationError("服务端未配置安全会话签名，拒绝创建无保护工作区")
    supplied = request.headers.get("Authorization", "")
    # 2026-11-08：账号级持久化（用户澄清「不改动账号体系」= 不写死本机登录，
    # 而非不介入后端 / 不存数据）。仅在显式携带稳定标识时走可替换的解析层；
    # 未携带时保持原有随机匿名行为，令牌签发与租户隔离逻辑一行未改。
    payload = body or {}
    account_key = str(payload.get("account_key") or "").strip()
    account_mode = str(payload.get("account_mode") or "").strip()
    account_info = None
    if account_key:
        from senta.auth.account_registry import AccountRegistry
        principal, account_info = AccountRegistry(request.app).resolve(account_mode, account_key)
    elif supplied.lower().startswith("bearer "):
        incoming = service.verify_access(supplied[7:].strip())
        # Bootstrap can refresh customer delivery credentials but never propagates
        # admin/key/device scopes into the customer surface.
        principal = Principal(identity_type=incoming.identity_type, identity_id=incoming.identity_id,
                              tenant_id=incoming.tenant_id, scopes=frozenset({SCOPE_READ, SCOPE_WRITE}))
    else:
        identity = "anon-" + secrets.token_hex(16)
        principal = Principal(identity_type=IdentityType.USER, identity_id=identity,
                              tenant_id=identity, scopes=frozenset({SCOPE_READ, SCOPE_WRITE}))
    pair = service.issue(principal)
    result = {**asdict(pair), "user_id": principal.identity_id, "capabilities": capabilities(request)}
    if account_info is not None:
        result["account"] = account_info
    return ok(result, request)


@router.post("/auth/register")
def auth_register(request: Request, body: dict):
    """普通账户注册：本机（校验码=账号=密码）或邮箱（邮箱+密码即注册，无验证码服务）。"""
    _auth_throttle(request, "register")
    payload = body or {}
    mode = str(payload.get("mode") or "").strip().lower()
    login = str(payload.get("login") or payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    device_secret = str(payload.get("device_secret") or "")
    if mode == "local" and not password:
        password = login  # 本机模式：校验码同时作为密码
    from senta.auth.login_modes import LoginService
    principal, account = LoginService(request.app).register(mode, login, password, device_secret)
    return _issued(request, principal, account)


@router.post("/auth/login")
def auth_login(request: Request, body: dict):
    _auth_throttle(request, "login")
    payload = body or {}
    mode = str(payload.get("mode") or "").strip().lower()
    login = str(payload.get("login") or payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    device_secret = str(payload.get("device_secret") or "")
    if mode == "local" and not password:
        password = login
    from senta.auth.login_modes import LoginService
    service = LoginService(request.app)
    try:
        principal, account = service.login(mode, login, password, device_secret)
    except AuthenticationError:
        # 本机模式可「登录即注册」：同一台设备首次进入时少一次失败往返，
        # 也不会在浏览器控制台留下一个预期内的 401。邮箱模式仍要求显式注册。
        if mode == "local" and payload.get("auto_register"):
            principal, account = service.register(mode, login, password, device_secret)
        else:
            raise
    return _issued(request, principal, account)


@router.post("/auth/guest")
def auth_guest(request: Request, body: dict):
    """内测码登录：游客身份，独立名单（上限 20），与商业化账号分开保存。"""
    _auth_throttle(request, "guest")
    code = str((body or {}).get("code") or "").strip()
    from senta.auth.login_modes import LoginService
    principal, account = LoginService(request.app).guest_login(code)
    return _issued(request, principal, account)


@router.get("/auth/me")
def auth_me(request: Request, principal=Depends(customer_principal)):
    from senta.auth.login_modes import LoginService
    account = LoginService(request.app).profile(principal.identity_id)
    kernel = request.app.state.kernel
    projects = kernel.list_projects(limit=1000, tenant_id=principal.tenant_id)
    return ok({"account": account, "tenant_id": principal.tenant_id,
               "user_id": principal.identity_id,
               "projects": len(projects),
               "decisions": sum(len(kernel.list_decisions(p.project_id)) for p in projects)}, request)


def _auth_throttle(request: Request, bucket: str, limit: int = 30) -> None:
    """按 IP + 小时限流，避免登录接口被暴力枚举；不影响正常重试。"""
    remote = request.client.host if request.client else "proxy"
    remote_hash = hashlib.sha256(remote.encode()).hexdigest()[:20]
    hour = int(time.time() // 3600)
    if not request.app.state.client_jobs._consume(f"auth:{bucket}:{remote_hash}:{hour}", 1, limit, 3700):
        raise PermissionDeniedError("登录尝试过于频繁，请稍后重试")


def _issued(request: Request, principal: Principal, account: dict):
    service = request.app.state.token_service
    if service is None:
        raise AuthenticationError("服务端未配置安全会话签名，拒绝签发凭据")
    pair = service.issue(principal)
    return ok({**asdict(pair), "user_id": principal.identity_id,
               "account": account, "capabilities": capabilities(request)}, request)


@router.post("/refresh")
def refresh(request: Request, body: dict):
    token = str(body.get("refresh_token") or "")
    if not token or len(token) > 8000:
        raise AuthenticationError("缺少有效刷新凭据")
    service = request.app.state.token_service
    if service is None:
        raise AuthenticationError("服务端未装配令牌签发能力")
    # TokenService exposes no public "inspect refresh" operation. Verify the signed
    # payload before rotation so an existing admin refresh token cannot be repurposed
    # through the anonymous customer endpoint. refresh() below still enforces family
    # generation/replay semantics atomically.
    payload = service._verify(token)
    if payload.get("kind") != "refresh" or set(payload.get("scopes", [])) - {SCOPE_READ, SCOPE_WRITE}:
        raise PermissionDeniedError("客户会话仅允许读写范围")
    pair = service.refresh(token)
    return ok(asdict(pair), request)


@router.get("/capabilities")
def client_capabilities(request: Request, principal=Depends(customer_principal)):
    return ok(capabilities(request), request)


@router.get("/framework")
def client_framework(request: Request, principal=Depends(customer_principal)):
    """只读：文档一逐条登记 + 扩展点实际绑定情况。

    存在的意义是让「哪些做了、哪些只是接口、哪些要外部依赖」当场可查，
    而不是靠交付文档里的自述。只返回编号与状态，不返回实现细节。
    """
    from senta.framework.coverage import (
        STATUS_EXTERNAL,
        STATUS_PARTIAL,
        STATUS_RESERVED,
        coverage_summary,
        features_by_status,
    )

    ext = getattr(request.app.state, "extensions", None)
    roles = getattr(request.app.state, "role_registry", None)
    return ok({
        "coverage": coverage_summary(),
        "gaps": {
            "partial": [r.fid for r in features_by_status(STATUS_PARTIAL)],
            "reserved": [r.fid for r in features_by_status(STATUS_RESERVED)],
            "external": [r.fid for r in features_by_status(STATUS_EXTERNAL)],
        },
        "extensions": ext.describe() if ext is not None else None,
        "roles": roles.snapshot() if roles is not None else None,
        "honest_note": "reserved / partial 不计入已实现；configured_unverified 表示已配置但未经真实供应商验证。",
    }, request)


def _latest_analysis(kernel, decision_id: str, context_version: int, allow_stale: bool = False) -> dict | None:
    analyses = [
        row for row in kernel.docs.list("client_analysis", filters={"decision_id": decision_id}, limit=1000)
        if row.get("decision_id") == decision_id
    ]
    current = [row for row in analyses if int(row.get("context_version", -1)) == context_version]
    candidates = current or (analyses if allow_stale else [])
    return max(candidates, key=lambda row: row.get("created_at", "")) if candidates else None


def _workspace_result(kernel, decision) -> dict:
    result = kernel.get_result(decision.decision_id)
    analysis = _latest_analysis(kernel, decision.decision_id, decision.version, allow_stale=True)
    historical = None
    if result is None:
        rows = kernel.docs.list("decision_result", filters={"decision_id": decision.decision_id}, limit=1000)
        historical = max(rows, key=lambda row: row.get("created_at", "")) if rows else None
    shown = result.to_dict() if result else historical or (analysis or {}).get("result")
    result_version = (shown or {}).get("context_version")
    if shown:
        suffix = str(shown.get("result_id", "")).removeprefix(decision.decision_id + "-v")
        raw_version = suffix.split("-", 1)[0]
        if raw_version.isdigit():
            result_version = int(raw_version)
    if result_version is None:
        result_version = (analysis or {}).get("context_version", decision.version)
    # Never attach an older AI explanation to newly recomputed current rules.
    if analysis and int(analysis.get("context_version", -1)) != result_version:
        analysis = _latest_analysis(kernel, decision.decision_id, result_version)
    return {
        "decision_id": decision.decision_id,
        "context_version": result_version if result_version is not None else decision.version,
        "source_version": result_version if result_version is not None else decision.version,
        "current_context_version": decision.version,
        "result_stale": shown is not None and result_version != decision.version,
        "currentDecisionResult": shown,
        "analysis_summary": analysis.get("analysis_summary", "") if analysis else "",
        "model_analysis": analysis.get("model_analysis") if analysis else None,
        "deliberation": analysis.get("deliberation") if analysis else None,
        "usage": analysis.get("usage", []) if analysis else [],
        "degraded": analysis.get("degraded") if analysis else None,
        "model_switch": analysis.get("model_switch") if analysis else None,
        "model_error": analysis.get("model_error") if analysis else None,
    }


@router.get("/workspace/{project_id}")
def workspace(request: Request, project_id: str, conversation_id: str = "", principal=Depends(customer_principal)):
    kernel = request.app.state.kernel
    project = kernel.get_project(project_id)
    ensure_project_tenant(request, project)
    conversations = kernel.docs.list("conversation", project_id=project_id, limit=200)
    if conversation_id:
        conversation = kernel.get_conversation(conversation_id)
        if conversation.project_id != project_id:
            raise PermissionDeniedError("会话不属于当前项目")
    elif conversations:
        conversation_id = conversations[-1]["conversation_id"]
    messages = [m.to_dict() for m in kernel.list_messages(conversation_id, limit=2000, latest=True)] if conversation_id else []
    decision_models = kernel.list_decisions(project_id)
    decisions = [d.to_dict() for d in decision_models]
    results = [_workspace_result(kernel, decision) for decision in decision_models]
    analysis_bydecision = {item["decision_id"]: item for item in results}
    evidence = [e.to_dict() for e in kernel.list_evidence(project_id)]
    profile = request.app.state.profile_service.summarize(project_id) if project.metadata.get("profile_enabled", True) else None
    tasks = kernel.docs.list("client_task", project_id=project_id, limit=1000)
    visible_tasks = [{k: r.get(k) for k in ("task_id", "kind", "status", "stage", "target", "created_at", "updated_at", "cancel_requested")}
                     for r in tasks if r.get("tenant_id") == principal.tenant_id]
    activity = [{"task_id": t["task_id"], "kind": t["kind"], "stage": t["stage"],
                 "status": t["status"], "created_at": t["updated_at"]} for t in visible_tasks[-30:]]
    analysis = kernel.docs.list("client_analysis", project_id=project_id, limit=1000)
    return ok({"project": project.to_dict(), "profile_enabled": bool(project.metadata.get("profile_enabled", True)),
               "conversations": conversations, "conversation_id": conversation_id,
               "messages": messages, "decisions": decisions, "results": results,
               "analysis_bydecision": analysis_bydecision, "evidence": evidence, "profile": profile,
               "activity": activity, "tasks": visible_tasks, "analyses": analysis[-20:]}, request)


@router.patch("/projects/{project_id}/preferences")
def patch_preferences(request: Request, project_id: str, body: dict, principal=Depends(customer_principal)):
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有写入权限")
    if set(body) - {"profile_enabled"} or not isinstance(body.get("profile_enabled"), bool):
        raise ValidationError("仅支持布尔字段 profile_enabled")
    kernel = request.app.state.kernel
    project = kernel.get_project(project_id)
    ensure_project_tenant(request, project)
    metadata = dict(project.metadata)
    metadata["profile_enabled"] = body["profile_enabled"]
    updated = kernel.patch_project(project_id, metadata=metadata)
    return ok({"project_id": updated.project_id, "profile_enabled": bool(updated.metadata["profile_enabled"])}, request)


@router.post("/chat/{conversation_id}", status_code=202)
def chat(request: Request, conversation_id: str, body: dict, principal=Depends(customer_principal)):
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有写入权限")
    kernel = request.app.state.kernel
    conversation = kernel.get_conversation(conversation_id)
    ensure_project_tenant(request, kernel.get_project(conversation.project_id))
    content = body.get("content")
    if not isinstance(content, str) or not content.strip():
        raise ValidationError("请输入内容后再发送")
    if len(content) > 16000:
        raise ValidationError("单条输入超过16000字符，请分段发送；草稿不会被服务端截断")
    locale = body.get("locale", "zh-CN")
    if locale not in _ALLOWED_LOCALES:
        raise ValidationError("当前支持简中、繁中、英语和日语")
    channel = body.get("channel", "rational")
    if channel not in _ALLOWED_CHANNELS:
        raise ValidationError("交流通道必须为 rational 或 emotional")
    # F06.2：语气档由用户选，服务端只接受三档；非法值退回默认（不报错打断对话）
    tone = str(body.get("tone") or "gentle")
    if tone not in {"gentle", "direct", "rigorous"}:
        raise ValidationError("语气档必须为 gentle / direct / rigorous")
    clean = {"content": content.strip(), "locale": locale, "channel": channel, "tone": tone,
             "idempotency_key": body.get("idempotency_key")}
    return ok(request.app.state.client_jobs.submit("chat", conversation.project_id, conversation_id, clean, principal), request)


@router.post("/compare/{decision_id}", status_code=202)
def compare(request: Request, decision_id: str, body: dict, principal=Depends(customer_principal)):
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有写入权限")
    kernel = request.app.state.kernel
    context = kernel.get_decision(decision_id)
    ensure_project_tenant(request, kernel.get_project(context.project_id))
    if str(context.status) not in {"confirmed", "evaluated", "approved"}:
        raise ValidationError("请先确认当前背景，再开始比较")
    mode = body.get("mode", "quick")
    if mode not in {"quick", "deep"}:
        raise ValidationError("比较模式必须为quick或deep")
    reasoning_effort = body.get("reasoning_effort", "low")
    if reasoning_effort not in _ALLOWED_REASONING_EFFORTS:
        raise ValidationError("reasoning_effort 必须为 low 或 high")
    locale = body.get("locale", "zh-CN")
    if locale not in _ALLOWED_LOCALES:
        raise ValidationError("当前支持简中、繁中、英语和日语")
    clean = {"mode": mode, "locale": locale, "reasoning_effort": reasoning_effort,
             "idempotency_key": body.get("idempotency_key")}
    return ok(request.app.state.client_jobs.submit("compare", context.project_id, decision_id, clean, principal), request)


@router.get("/tasks/{task_id}")
def get_task(request: Request, task_id: str, principal=Depends(customer_principal)):
    return ok(request.app.state.client_jobs.get(task_id, principal.tenant_id), request)


@router.post("/tasks/{task_id}/cancel")
def cancel_task(request: Request, task_id: str, principal=Depends(customer_principal)):
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有取消权限")
    return ok(request.app.state.client_jobs.cancel(task_id, principal.tenant_id), request)


@router.get("/decisions/{decision_id}/versions")
def decision_versions(request: Request, decision_id: str, principal=Depends(customer_principal)):
    kernel = request.app.state.kernel
    decision = kernel.get_decision(decision_id)
    ensure_project_tenant(request, kernel.get_project(decision.project_id))
    versions = []
    rule_rows = kernel.docs.list("decision_result", filters={"decision_id": decision_id}, limit=1000)
    analysis_rows = kernel.docs.list("client_analysis", filters={"decision_id": decision_id}, limit=1000)
    for version in kernel.list_decision_versions(decision_id):
        snapshot = DecisionContext.model_validate(
            kernel.docs.get_by_business_id("decision_version", f"{decision_id}-v{version}")
        )
        rules = [r for r in rule_rows if str(r.get("result_id", "")).startswith(f"{decision_id}-v{version}-")]
        analyses = [a for a in analysis_rows if int(a.get("context_version", -1)) == version]
        analysis = max(analyses, key=lambda a: a.get("created_at", "")) if analyses else None
        rule = max(rules, key=lambda r: r.get("created_at", "")) if rules else (analysis or {}).get("result")
        bundle = {**(analysis or {}), "currentDecisionResult": rule,
                  "context_version": version, "source_version": version,
                  "current_context_version": decision.version, "result_stale": version != decision.version}
        versions.append({"version": version, "context": snapshot.to_dict(),
                         "version_log": [entry for entry in snapshot.version_log if entry.get("version") == version],
                         "result": bundle if rule or analysis else None})
    return ok({"decision_id": decision_id, "versions": versions}, request)


@router.get("/decisions/{decision_id}/report")
def decision_report(request: Request, decision_id: str, principal=Depends(customer_principal)):
    kernel = request.app.state.kernel
    decision = kernel.get_decision(decision_id)
    ensure_project_tenant(request, kernel.get_project(decision.project_id))
    report = _latest_analysis(kernel, decision_id, decision.version, allow_stale=True)
    return ok({**_workspace_result(kernel, decision), "report": report}, request)


@router.get("/evidence/{evidence_id}/download")
def download_evidence(request: Request, evidence_id: str, principal=Depends(customer_principal)):
    kernel = request.app.state.kernel
    evidence = kernel.get_evidence(evidence_id)
    ensure_project_tenant(request, kernel.get_project(evidence.project_id))
    raw = kernel.storage.objects().get(evidence.raw_ref)
    return Response(raw, media_type="application/octet-stream",
                    headers={"Content-Disposition": f'attachment; filename="{evidence_id}.bin"',
                             "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


# ══════════════════════════════════════════════════════════════════════════
# 2.0.0 第三轮：把「能接的接口」接到用户真的能点到的地方
# --------------------------------------------------------------------------
# 每个端点都先做租户校验再返回数据；返回体统一六字段信封；
# 不在这里偷偷改决策结论，只暴露「现在走到哪、能补什么、稳不稳、话对不对得上」。
# ══════════════════════════════════════════════════════════════════════════

def _decision_or_403(request: Request, decision_id: str):
    kernel = request.app.state.kernel
    decision = kernel.get_decision(decision_id)
    ensure_project_tenant(request, kernel.get_project(decision.project_id))
    return kernel, decision


@router.get("/decisions/{decision_id}/chain")
def decision_chain(request: Request, decision_id: str, principal=Depends(customer_principal)):
    """N06.1：九段链进度——现在走到哪一步、下一步是什么。"""
    kernel, _decision = _decision_or_403(request, decision_id)
    return ok(kernel.chain_state(decision_id), request)


@router.post("/decisions/{decision_id}/label")
def decision_label(request: Request, decision_id: str, body: dict,
                   principal=Depends(customer_principal)):
    """N05.1：给决策起一个能念出口的名字（内部 ID 与归属不变）。"""
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有修改权限")
    kernel, _decision = _decision_or_403(request, decision_id)
    label = str((body or {}).get("label") or "").strip()
    if not label:
        raise ValidationError("请提供 label")
    return ok(kernel.set_readable_label(decision_id, label), request)


@router.post("/decisions/{decision_id}/third-option")
def decision_third_option(request: Request, decision_id: str, body: dict,
                          principal=Depends(customer_principal)):
    """F16.1 / F24.3：补出被漏掉的第三类走法（缩小/延期/暂不行动/组合/分阶段/试点/补资料）。"""
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有修改权限")
    kernel, _decision = _decision_or_403(request, decision_id)
    strategy = str((body or {}).get("strategy") or "").strip()
    if not strategy:
        raise ValidationError("请提供 strategy", details={"allowed": [
            "combine", "stage", "pilot", "gather_info", "scale_down", "defer", "do_nothing"]})
    return ok(kernel.add_third_option_candidate(
        decision_id, strategy, reason=str((body or {}).get("reason") or "")), request)


@router.post("/decisions/{decision_id}/scenarios")
def decision_scenarios(request: Request, decision_id: str, body: dict | None = None,
                       principal=Depends(customer_principal)):
    """F17.3：一次生成正常/乐观/困难三情景，并给出结论是否随情景改变。"""
    kernel, _decision = _decision_or_403(request, decision_id)
    from senta.decision.rollout import scenario_summary, three_scenarios

    scenarios = three_scenarios(_decision, hard_action=kernel.engine.hard_action)
    for scenario in scenarios:
        kernel.docs.save("scenario", scenario.scenario_id, _decision.project_id, scenario.to_dict())
    kernel.audit.record("decision.scenarios_built", actor="rule:engine",
                        project_id=_decision.project_id, entity_id=decision_id,
                        payload={"kinds": [s.kind for s in scenarios]})
    return ok({
        "scenarios": [s.to_dict() for s in scenarios],
        "summary": scenario_summary(scenarios),
        "assumptions": "乐观=成本/工期各 -15%；困难=成本/工期/风险各 +30%。这些是假设，不是预测。",
    }, request)


@router.get("/decisions/{decision_id}/rollout")
def decision_rollout(request: Request, decision_id: str, principal=Depends(customer_principal)):
    """F17.2：选了之后会走哪几步、每步靠什么、什么条件下停手。"""
    kernel, decision = _decision_or_403(request, decision_id)
    result = kernel.get_result(decision_id)
    from senta.decision.rollout import rollout_stages

    if result is not None and result.rollout:
        return ok(result.rollout, request)
    rows = result.score_rows if result else []
    return ok(rollout_stages(decision, rows, result.recommended_option_id if result else None), request)


@router.get("/decisions/{decision_id}/factlock")
def decision_factlock(request: Request, decision_id: str, principal=Depends(customer_principal)):
    """N11.3：四种语言版本的事实锁——数字、硬约束、推荐项必须一致。"""
    kernel, decision = _decision_or_403(request, decision_id)
    from senta.i18n.factlock import compare_locales, fact_sheet

    sheet = fact_sheet(decision, kernel.get_result(decision_id))
    return ok({"sheet": sheet, "comparison": compare_locales(sheet)}, request)


@router.post("/decisions/{decision_id}/provenance/sign")
def provenance_sign(request: Request, decision_id: str, principal=Depends(customer_principal)):
    """N09.1：给当前档案签名；种子存服务端，重启后仍可验。"""
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有签发权限")
    kernel, _decision = _decision_or_403(request, decision_id)
    from senta.io.context_file import DecisionContextFile
    from senta.provenance.signer import PersistentSigner

    archive = DecisionContextFile(kernel).build(decision_id)
    # 签名覆盖"决策档案本体"，不覆盖审计尾部：审计尾部会因"本次签名"这件事本身
    # 而增长，把它算进去会导致签完立刻验不过（自己把自己改脏）。
    archive.pop("audit_tail", None)
    content = __import__("json").dumps(archive, ensure_ascii=False, sort_keys=True)
    signer = PersistentSigner(kernel.storage.kv())
    envelope = signer.sign_and_store(decision_id, content)
    kernel.audit.record("provenance.signed", actor="user", project_id=_decision.project_id,
                        entity_id=decision_id, payload={"key_id": envelope["key_id"]})
    return ok({"decision_id": decision_id, "envelope": envelope,
               "note": "这是完整性证明：内容未被改动、签发方是同一部署；不代表内容为真。"}, request)


@router.get("/decisions/{decision_id}/provenance/verify")
def provenance_verify(request: Request, decision_id: str, principal=Depends(customer_principal)):
    """N09.4：拿当前档案再验一次签名；服务重启后同样有效。"""
    kernel, _decision = _decision_or_403(request, decision_id)
    from senta.io.context_file import DecisionContextFile
    from senta.provenance.signer import PersistentSigner

    archive = DecisionContextFile(kernel).build(decision_id)
    archive.pop("audit_tail", None)
    content = __import__("json").dumps(archive, ensure_ascii=False, sort_keys=True)
    outcome = PersistentSigner(kernel.storage.kv()).verify_stored(decision_id, content)
    return ok({"decision_id": decision_id, **outcome}, request)


@router.post("/decisions/{decision_id}/suggest-options")
def suggest_options(request: Request, decision_id: str, body: dict | None = None,
                    principal=Depends(customer_principal)):
    """F11.2：系统补全候选（模板级，明确标注「未经确认、非模型生成」）。"""
    kernel, decision = _decision_or_403(request, decision_id)
    payload = body or {}
    existing = [o.name for o in decision.options]
    suggestions = [
        {"name": "维持现状 / 暂不行动", "source": "system_template",
         "status": "candidate_needs_user_confirmation",
         "why": "任何选择都该有「不改变」作为基线"},
        {"name": "先小范围试点再决定", "source": "system_template",
         "status": "candidate_needs_user_confirmation",
         "why": "不确定性高时，先降低一次性投入"},
        {"name": "把首选做小一档", "source": "system_template",
         "status": "candidate_needs_user_confirmation",
         "why": "成本或工期接近上限时，缩小规模仍能拿到主要收益"},
    ]
    deduped = [s for s in suggestions if s["name"] not in existing]
    used_model = False
    ai_suggestions: list[dict] = []
    if payload.get("use_model"):
        # 只有显式要求才调用模型；且输出仍标注为候选，不进评分
        from senta.models.routing import analyze_task

        analysis = analyze_task(request.app.state.gateway, decision.problem)
        used_model = bool(analysis.get("available"))
        ai_suggestions = [
            {"name": name, "source": "model_candidate",
             "status": "candidate_needs_user_confirmation",
             "why": "模型根据问题描述给出，未经你确认"}
            for name in analysis.get("options_mentioned", [])[:3]
        ]
    return ok({
        "decision_id": decision_id,
        "suggestions": deduped + ai_suggestions,
        "existing_options": existing,
        "model_used": used_model,
        "note": "模板候选不会自动进入方案池，也不会参与评分；需要你确认后手动加入。"
                + ("" if used_model else "本次未调用模型。"),
    }, request)


@router.get("/presets/perspectives")
def list_perspective_presets(request: Request, principal=Depends(customer_principal)):
    """F19.1：收入 / 现金流 / 家庭责任三组处境预置（不是人口标签）。"""
    from senta.conversation.presets import list_presets

    return ok(list_presets(), request)


@router.post("/projects/{project_id}/perspectives/from-presets")
def perspective_from_presets(request: Request, project_id: str, body: dict,
                             principal=Depends(customer_principal)):
    """F19.1：把处境预置存成一条可编辑的审议视角。"""
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有修改权限")
    kernel = request.app.state.kernel
    ensure_project_tenant(request, kernel.get_project(project_id))
    from senta.conversation.presets import build_perspective_payload

    selection = (body or {}).get("selection") or {}
    if not isinstance(selection, dict) or not selection:
        raise ValidationError("请提供 selection，例如 {\"income\": \"volatile\", \"family\": \"care\"}")
    payload = build_perspective_payload(selection, name=str((body or {}).get("name") or "我的处境"))
    perspective = request.app.state.orchestrator.create_perspective(
        project_id, payload["name"], payload["description"],
        payload["variables"], payload["dimension_weights"], source="user_selected",
    )
    return ok({"perspective": perspective.to_dict(), "built": payload, "project_id": project_id}, request)


@router.get("/budget")
def budget_status(request: Request, principal=Depends(customer_principal)):
    """F32.4：预算状态与策略（不触发任何调用）。"""
    from senta.governance.budget import snapshot

    return ok(snapshot(getattr(request.app.state, "gateway", None), request.app.state.config), request)


@router.get("/triage")
def triage(request: Request, text: str = "", principal=Depends(customer_principal)):
    """N01.1 / N01.3 / N01.5：意图、分级、路由一次看清（规则优先，模型可选）。"""
    from senta.models import routing

    decision = routing.classify_intent(text)
    models = [n for n in ("deepseek", "kimi") if n in request.app.state.gateway.adapters]
    route = routing.route(decision.intent, available_models=models,
                          high_risk=False, has_material=False)
    return ok({
        "text": text[:500],
        "intent": decision.to_dict(),
        "route": route.to_dict(),
        "router_contract": routing.router_only(),
        "note": "分流与分析是两个角色：分流只判断走哪条路，分析才拆目标与缺口。",
    }, request)


@router.get("/provenance/roles")
def provenance_roles(request: Request, principal=Depends(customer_principal)):
    """N09.2：内容角色四分类（非生成 / 辅助分析 / 审查 / 格式处理）。"""
    from senta.provenance.labels import ROLE_LABELS, describe_role

    return ok({
        "roles": {role: describe_role(role) for role in ROLE_LABELS},
        "note": "角色说明用途，来源标签说明谁写的、改没改过；两者正交，都要标。",
    }, request)


@router.post("/tasks/{task_id}/retry")
def retry_task(request: Request, task_id: str, principal=Depends(customer_principal)):
    """F32.3：只重试失败的那一段，已完成且已计费的部分不重跑。"""
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有重试权限")
    from senta.models.retry import partial_retry_plan, stage_summary

    jobs = request.app.state.client_jobs
    row = jobs.get(task_id, principal.tenant_id)
    state = stage_summary(row)
    plan = partial_retry_plan(
        completed=[s for s in ("understand", "build_context", "compare") if row.get("stage") != s],
        failed=[str(row.get("stage") or "")] if state["failed"] else [],
    )
    return ok({
        "task_id": task_id,
        "status": row.get("status"),
        "stage": row.get("stage"),
        "retryable": state["retryable"],
        "advice": state["advice"],
        "retry_plan": plan,
        "note": "失败任务可用同一 idempotency_key 重新提交，服务端会复用已完成的结果。",
    }, request)


# ─────────────────── F01.1 项目成员：一起做决定的人 ───────────────────

@router.get("/projects/{project_id}/members")
def list_members(request: Request, project_id: str, principal=Depends(customer_principal)):
    """F01.1：谁参与这个决定、各自在意什么。成员不是账号，不承担鉴权。"""
    kernel = request.app.state.kernel
    project = kernel.get_project(project_id)
    ensure_project_tenant(request, project)
    return ok({
        "project_id": project.project_id,
        "members": [m.model_dump(mode="json") for m in project.members],
        "note": "成员字段只用于说明参与者与关注点，权限仍按租户与账号判定。",
    }, request)


@router.post("/projects/{project_id}/members")
def add_member(request: Request, project_id: str, body: dict, principal=Depends(customer_principal)):
    """新增成员。同名成员不重复建，改为更新角色与关注点。"""
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有写入权限")
    from senta.domain.project import ProjectMember

    name = str(body.get("name") or "").strip()
    if not name:
        raise ValidationError("成员姓名不能为空", details={"field": "name"})
    role = str(body.get("role") or "participant")
    if role not in {"owner", "participant", "advisor", "reviewer"}:
        raise ValidationError("role 只能是 owner/participant/advisor/reviewer",
                              details={"field": "role"})
    concerns = body.get("concerns") or []
    if not isinstance(concerns, list) or any(not isinstance(c, str) for c in concerns):
        raise ValidationError("concerns 必须是字符串数组", details={"field": "concerns"})
    kernel = request.app.state.kernel
    project = kernel.get_project(project_id)
    ensure_project_tenant(request, project)
    members = list(project.members)
    existing = next((m for m in members if m.name == name), None)
    if existing is not None:
        existing.role = role
        existing.concerns = concerns
        existing.note = str(body.get("note") or existing.note)
        member = existing
        created = False
    else:
        member = ProjectMember(
            member_id=f"M-{project.project_id}-{len(members) + 1:03d}",
            name=name, role=role, concerns=concerns, note=str(body.get("note") or ""),
            as_perspective=bool(body.get("as_perspective", True)),
        )
        members.append(member)
        created = True
    kernel.patch_project(project_id, members=members)
    return ok({"member": member.model_dump(mode="json"), "created": created,
               "members_count": len(members)}, request)


@router.delete("/projects/{project_id}/members/{member_id}")
def remove_member(request: Request, project_id: str, member_id: str,
                  principal=Depends(customer_principal)):
    """移除成员。只删成员记录，不动该成员留下的任何输入与证据。"""
    if not principal.has_scope(SCOPE_WRITE):
        raise PermissionDeniedError("当前会话没有写入权限")
    from senta.core.errors import NotFoundError

    kernel = request.app.state.kernel
    project = kernel.get_project(project_id)
    ensure_project_tenant(request, project)
    remaining = [m for m in project.members if m.member_id != member_id]
    if len(remaining) == len(project.members):
        raise NotFoundError(f"成员不存在: {member_id}")
    kernel.patch_project(project_id, members=remaining)
    return ok({"project_id": project_id, "removed": member_id,
               "members_count": len(remaining)}, request)
