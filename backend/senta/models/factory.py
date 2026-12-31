"""按配置构建 ModelGateway：competition/dev/test 默认全 Mock；production 可选真实端点。

供应商配置中的密钥只允许以 ``${ENV_VAR}`` 占位符引用。工厂不会把密钥写进
日志、跳过原因或审计记录。``enabled: false`` 的供应商保留配置接口但不会注册。
"""

from __future__ import annotations

from senta.models.base import ModelAdapter
from senta.models.gateway import ModelGateway
from senta.models.mock import MockAdapter
from senta.models.persona_mock import PersonaMockAdapter

_DEFAULT_PERSONA_MODELS = ["persona_a", "persona_b", "persona_c"]
_PROTOCOLS = {"openai_compat", "anthropic"}


def _resolve_secret(value: str, env: dict | None = None) -> str:
    """解析 ${ENV_VAR}；变量缺失返回空串，不回显变量值。"""
    import os

    text = (value or "").strip()
    if text.startswith("${") and text.endswith("}"):
        return (env or os.environ).get(text[2:-1], "")
    return text


def _build_real_adapter(spec: dict, env: dict | None = None) -> ModelAdapter:
    protocol = spec.get("protocol", "openai_compat")
    if protocol not in _PROTOCOLS:
        raise ValueError(f"未知供应商协议: {protocol}（支持 {sorted(_PROTOCOLS)}）")
    api_key = _resolve_secret(spec.get("api_key", ""), env)
    base_url = spec.get("base_url", "")
    timeout = int(spec.get("timeout_seconds", 60))
    name = str(spec.get("name") or "")
    if protocol == "openai_compat":
        from senta.models.openai_compat import OpenAICompatAdapter

        return OpenAICompatAdapter(
            base_url=base_url,
            api_key=api_key,
            chat_model=spec.get("chat_model", ""),
            vision_model=spec.get("vision_model", ""),
            embedding_model=spec.get("embedding_model", ""),
            timeout_seconds=timeout,
            provider_name=str(spec.get("provider") or name or "openai_compat_endpoint"),
            adapter_name=name or "openai_compat",
            request_profile=str(spec.get("request_profile") or name or "generic"),
            reasoning_effort=str(spec.get("reasoning_effort") or ""),
            pricing=spec.get("pricing") or {},
        )
    from senta.models.anthropic import AnthropicAdapter

    return AnthropicAdapter(
        base_url=base_url or "https://api.anthropic.com",
        api_key=api_key,
        chat_model=spec.get("chat_model", "claude-sonnet-4-5"),
        vision_model=spec.get("vision_model", ""),
        timeout_seconds=timeout,
    )


def build_gateway(config: dict, on_call=None, mock_scripts: dict | None = None) -> ModelGateway:
    models_cfg = config.get("models", {})
    adapters: dict[str, ModelAdapter] = {"mock": MockAdapter(scripts=mock_scripts)}
    for name in models_cfg.get("persona_models", _DEFAULT_PERSONA_MODELS):
        adapters[name] = PersonaMockAdapter(name)

    skipped: list[str] = []
    real_models_enabled = models_cfg.get("enabled") is not False
    for spec in models_cfg.get("providers", []) or []:
        name = str(spec.get("name") or "?")
        if not real_models_enabled:
            skipped.append(f"{name}: models.enabled=false")
            continue
        if spec.get("enabled") is False:
            skipped.append(f"{name}: disabled")
            continue
        try:
            adapter = _build_real_adapter(spec)
        except Exception as exc:
            # 构造期异常仅包含配置类别，禁止拼接或回显 api_key。
            skipped.append(f"{name}: {exc}")
            continue
        adapters[name if name != "?" else adapter.name] = adapter

    # 旧式单适配器保持兼容。新生产配置不再使用 SDA_MODEL_API_KEY。
    if real_models_enabled and models_cfg.get("enabled") and not models_cfg.get("providers"):
        from senta.models.openai_compat import OpenAICompatAdapter

        try:
            adapters["openai_compat"] = OpenAICompatAdapter(
                base_url=models_cfg["base_url"],
                api_key=models_cfg.get("api_key", ""),
                chat_model=models_cfg.get("chat_model", ""),
                vision_model=models_cfg.get("vision_model", ""),
                embedding_model=models_cfg.get("embedding_model", ""),
                timeout_seconds=models_cfg.get("timeout_seconds", 60),
            )
        except Exception as exc:
            skipped.append(f"openai_compat: {exc}")

    cache = None
    if models_cfg.get("cache_enabled", True):
        from senta.storage.base import InMemoryKV

        cache = InMemoryKV()
    router = _build_router(models_cfg.get("routing"), adapters)
    gateway = ModelGateway(
        adapters=adapters,
        routes=models_cfg.get("routes", {}),
        cache=cache,
        on_call=on_call,
        daily_token_budget=models_cfg.get("daily_token_budget"),
        monthly_budget_cny=models_cfg.get("monthly_budget_cny"),
        fallback_order=models_cfg.get("fallback_order"),
        deliberation_pool=models_cfg.get("deliberation_pool", []),
        router=router,
    )
    gateway.skipped_providers = skipped
    return gateway


def _build_router(routing_cfg: dict | None, adapters: dict[str, ModelAdapter]):
    """按配置构建多维路由器。

    配置中但未注册的供应商（例如缺密钥或显式 disabled）不进入候选，避免路由审计
    把本地 Mock 结果错误标记为该供应商。未列出的本地 Mock/人格适配器会被安全地
    补为 local 候选，以维持离线测试和 L0 本地路径。
    """
    if not routing_cfg:
        return None
    from senta.models.router import ModelRouter, RoutingCandidate

    router = ModelRouter(
        privacy_policy=routing_cfg.get("privacy_policy", "any"),
        latency_window=int(routing_cfg.get("latency_window", 20)),
    )
    include_personas = bool(routing_cfg.get("include_persona_candidates", True))
    for spec in routing_cfg.get("candidates", []) or []:
        name = str(spec.get("name") or "")
        if not name or name not in adapters:
            continue
        router.add_candidate(RoutingCandidate(
            name=name,
            priority=float(spec.get("priority", 0)),
            privacy=spec.get("privacy", "cloud"),
            cost_per_1k_tokens_cny=float(spec.get("cost_per_1k_tokens_cny", 0)),
            latency_hint_ms=int(spec.get("latency_hint_ms", 1000)),
            token_limit=int(spec.get("token_limit", 0)),
            supports=set(spec.get("supports", []) or []),
        ))
    for name, adapter in adapters.items():
        if name in router.candidates:
            continue
        if name.startswith("persona_") and not include_personas:
            continue
        # 人格 Mock 是离线审议演示替身，不得被视为 L0 local_only 的规则路径。
        # 只有明确的 mock 适配器可自动成为 local 候选；生产基础配置也会显式
        # 限定 mock 仅支持 local_only。
        local = name == "mock"
        router.add_candidate(RoutingCandidate(
            name=name,
            priority=-100.0 if local else 0.0,
            privacy="local" if local else "cloud",
            supports=set(adapter.supports),
        ))
    return router
