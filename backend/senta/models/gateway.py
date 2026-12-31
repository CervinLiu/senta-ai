"""ModelGateway：能力路由、缓存、预算、调用记录与结构化校验。

业务层只调用本网关。供应商、端点和密钥只在配置与适配器内；网关绝不记录
请求头、完整原始响应或思维链。每一次网络调用在开始前预留输入上界与最大输出，
超时、5xx 和已收到但无法验证的响应均不会自动重发或跨供应商重投。
"""

from __future__ import annotations

import json
import re
import threading
import time
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from senta.core.errors import BudgetExceededError, ModelUnavailableError, ValidationError as SdaValidationError
from senta.core.hashing import stable_hash
from senta.models.base import ModelAdapter, ModelRequest, ModelResponse
from senta.models.capabilities import Capability
from senta.models.router import ModelRouter, RouteDecision


def _estimate_tokens(messages: list[dict]) -> int:
    """按 UTF-8 字节数上界估算输入 token，并加上消息协议开销。

    这是调用前的预算预留值而不是账单值。实际用量只以供应商 ``usage`` 为准。
    与原先 ``字符数/4`` 相比，该上界对中文、JSON 和多消息提示更保守，避免预算
    在高并发审议中被低估的输入吃穿。
    """
    encoded = json.dumps(messages, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    return max(1, len(encoded) + 16 * len(messages))


def _safe_error(error: Exception | None) -> str | None:
    """仅保留受控错误消息；未知异常不回显，避免将凭据或响应体写入审计。"""
    if error is None:
        return None
    if isinstance(error, ModelUnavailableError):
        text = error.message[:300]
        text = re.sub(r"(?i)(bearer\\s+)[^\\s,;]+", r"\\1[REDACTED]", text)
        text = re.sub(r"(?i)(api[_-]?key\\s*[=:]\\s*)[^\\s,;]+", r"\\1[REDACTED]", text)
        text = re.sub(r"\\b(sk|ak)-[A-Za-z0-9._-]+", "[REDACTED]", text)
        return text
    return type(error).__name__


def _ambiguous(error: Exception) -> bool:
    """判断本次请求是否可能已被供应商执行，必须停止自动重试。"""
    return isinstance(error, ModelUnavailableError) and bool(error.details.get("ambiguous"))


def _safe_model_error(error: ModelUnavailableError) -> ModelUnavailableError:
    """上抛给审议层的供应商错误只保留允许审计的字段与已脱敏消息。"""
    allowed = {key: error.details[key] for key in ("provider", "status_code", "ambiguous", "recorded")
               if key in error.details}
    return ModelUnavailableError(_safe_error(error) or "模型不可用", details=allowed)


class ModelGateway:
    def __init__(
        self,
        adapters: dict[str, ModelAdapter],
        routes: dict[str, str],
        cache: Any | None = None,
        on_call: Callable[[dict], None] | None = None,
        daily_token_budget: int | None = None,
        monthly_budget_cny: float | None = None,
        fallback_order: list[str] | None = None,
        deliberation_pool: list[str] | None = None,
        router: ModelRouter | None = None,
    ) -> None:
        self.adapters = adapters
        self.account_route: Callable[[], ModelAdapter | None] | None = None
        self.routes = routes
        self.cache = cache
        self.on_call = on_call
        self.daily_token_budget = daily_token_budget
        self.monthly_budget_cny = monthly_budget_cny
        # 空列表是生产的显式语义：供应商运行失败时不自动把结果换成 Mock。
        self.fallback_order = ["mock"] if fallback_order is None else list(fallback_order)
        self.deliberation_pool: list[str] = list(deliberation_pool or [])
        self.skipped_providers: list[str] = []
        self.router = router
        self.last_routing_decisions: list[RouteDecision] = []
        self._tokens_today = 0
        self._cost_month_cny = 0.0
        # 并发审议时，已发出但未返回的调用也必须占用预算。
        self._reserved_tokens = 0
        self._reserved_cost_cny = 0.0
        self._lock = threading.RLock()
        # Hosted text-only failover is explicitly enabled by deployment, never for tools.
        self.allow_ambiguous_text_fallback = False

    # ---------- 路由 ----------

    def _adapter_chain(self, capability: str, adapter: str | None = None,
                       allow_fallback: bool = True) -> list[ModelAdapter]:
        chain, _decision = self._route_chain(capability, adapter, allow_fallback)
        return [obj for _name, obj in chain]

    def _route_chain(
        self, capability: str, adapter: str | None, allow_fallback: bool,
        estimated_tokens: int = 0,
    ) -> tuple[list[tuple[str, ModelAdapter]], RouteDecision | None]:
        personal = self.account_route() if self.account_route is not None else None
        if personal is not None:
            # Account BYOK is exclusive: never leak its request to platform fallback.
            return [(personal.name, personal)], None
        if adapter is not None:
            if adapter not in self.adapters:
                alternatives = self._fallback_adapters(exclude={adapter}) if allow_fallback else []
                if alternatives:
                    return alternatives, None
                raise ModelUnavailableError(f"指定的适配器不存在: {adapter}")
            chain = [(adapter, self.adapters[adapter])]
            if allow_fallback:
                chain += self._fallback_adapters(exclude={adapter})
            return chain, None
        if self.router is not None:
            decision = self.router.decide(
                capability,
                estimated_tokens=estimated_tokens,
                budget_remaining_cny=self._budget_remaining_cny(),
            )
            self.last_routing_decisions.append(decision)
            if len(self.last_routing_decisions) > 100:
                del self.last_routing_decisions[:-100]
            if decision.chain:
                chain = [(name, self.adapters[name]) for name in decision.chain if name in self.adapters]
                if allow_fallback:
                    chain += self._fallback_adapters(exclude=set(decision.chain))
                if chain:
                    return chain, decision
            # 无合格或已注册候选：显式回退静态路由。未注册候选不会冒充实际适配器。
            decision.degraded = True
            decision.fallback_used = "static_routes"
            legacy = self._static_chain(capability, allow_fallback)
            if legacy:
                primary = legacy[0][0]
                decision.estimated_cost_cny = round(
                    self.router.estimate_cost_cny(primary, estimated_tokens), 6
                )
            return legacy, decision
        return self._static_chain(capability, allow_fallback), None

    def _static_chain(self, capability: str, allow_fallback: bool) -> list[tuple[str, ModelAdapter]]:
        primary = self.routes.get(capability, "mock")
        chain: list[tuple[str, ModelAdapter]] = []
        if primary in self.adapters:
            chain.append((primary, self.adapters[primary]))
        if allow_fallback:
            chain += self._fallback_adapters(exclude={primary})
        if chain:
            return chain
        # 仅未配置路由时的默认 primary=mock 可落入本地 Mock；配置了 unavailable
        # 等显式目标却没有适配器时，必须如实返回不可用，不能冒充已理解。
        if primary == "mock" and "mock" in self.adapters:
            return [("mock", self.adapters["mock"])]
        return []

    def _fallback_adapters(self, exclude: set[str]) -> list[tuple[str, ModelAdapter]]:
        chain: list[tuple[str, ModelAdapter]] = []
        for name in self.fallback_order:
            if name in self.adapters and name not in exclude:
                chain.append((name, self.adapters[name]))
                exclude.add(name)
        return chain

    def _budget_remaining_cny(self) -> float | None:
        if self.monthly_budget_cny is None:
            return None
        with self._lock:
            return max(0.0, self.monthly_budget_cny - self._cost_month_cny - self._reserved_cost_cny)

    # ---------- 预算 ----------

    def _check_budget(self, reserved_tokens: int, reserved_cost_cny: float) -> None:
        if (
            self.daily_token_budget is not None
            and self._tokens_today + self._reserved_tokens + reserved_tokens > self.daily_token_budget
        ):
            raise BudgetExceededError(
                "本次调用的输入上界与最大输出将超出每日 token 预算",
                details={
                    "used": self._tokens_today,
                    "reserved": self._reserved_tokens,
                    "requested_reservation": reserved_tokens,
                    "limit": self.daily_token_budget,
                },
            )
        if (
            self.monthly_budget_cny is not None
            and self._cost_month_cny + self._reserved_cost_cny + reserved_cost_cny > self.monthly_budget_cny
        ):
            raise BudgetExceededError(
                "本次调用估算费用将超出月度预算",
                details={
                    "used_cny": round(self._cost_month_cny, 6),
                    "reserved_cny": round(self._reserved_cost_cny, 6),
                    "estimated_cny": round(reserved_cost_cny, 6),
                    "limit_cny": self.monthly_budget_cny,
                },
            )

    def _reserve_budget(self, reserved_tokens: int, reserved_cost_cny: float) -> None:
        with self._lock:
            self._check_budget(reserved_tokens, reserved_cost_cny)
            self._reserved_tokens += reserved_tokens
            self._reserved_cost_cny += reserved_cost_cny

    def _release_budget(self, reserved_tokens: int, reserved_cost_cny: float) -> None:
        with self._lock:
            self._reserved_tokens = max(0, self._reserved_tokens - reserved_tokens)
            self._reserved_cost_cny = max(0.0, self._reserved_cost_cny - reserved_cost_cny)

    # ---------- 缓存 ----------

    def _cache_key(self, request: ModelRequest, adapter: str | None = None) -> str:
        return stable_hash(
            {
                "capability": request.capability,
                "messages": request.messages,
                "schema": request.json_schema,
                "temperature": request.temperature,
                "max_tokens": request.max_tokens,
                "reasoning_effort": request.metadata.get("reasoning_effort"),
                "template": request.prompt_template_version,
                # 指定适配器入键，防止多模型审议把 A 的结果归给 B。
                "adapter": adapter or "",
            }
        )

    # ---------- 记录 ----------

    def _response_cost_cny(self, response: ModelResponse, adapter_name: str) -> float | None:
        if response.cost_cny is not None:
            return max(0.0, float(response.cost_cny))
        # 云端响应未提供完整 usage/费率时，不能把路由预测伪装成实际供应商账单。
        if response.provider not in {"", "mock", "persona_mock", "rule"}:
            return None
        if self.router is None:
            return 0.0
        tokens = response.input_tokens + response.output_tokens
        return round(self.router.estimate_cost_cny(adapter_name, tokens), 8)

    def _record(
        self,
        request: ModelRequest,
        response: ModelResponse,
        status: str,
        error: Exception | None = None,
        routing: RouteDecision | None = None,
        adapter_name: str | None = None,
    ) -> None:
        if self.on_call is None:
            return
        resolved_adapter = adapter_name or response.adapter
        actual_cost = self._response_cost_cny(response, resolved_adapter)
        record = {
            "call_id": f"MC-{stable_hash({'r': request.messages, 't': time.time()})[:16]}",
            "trace_id": request.metadata.get("trace_id", ""),
            "tenant_id": str(request.metadata.get("tenant_id") or ""),
            "project_id": str(request.metadata.get("project_id") or ""),
            "capability": request.capability,
            "adapter": response.adapter,
            "provider": response.provider,
            "model": response.model,
            "prompt_template_version": request.prompt_template_version,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "cost_cny": actual_cost,
            "latency_ms": response.latency_ms,
            "cache_hit": response.cache_hit,
            "status": status,
            "result_hash": stable_hash(response.content),
            "error": _safe_error(error),
            # 上述三项是实际 API usage 附加明细；当前 ModelCall 旧模式会安全忽略未知键。
            "input_cached_tokens": response.input_cached_tokens,
            "input_cache_write_tokens": response.input_cache_write_tokens,
            "reasoning_tokens": response.reasoning_tokens,
            "cost_source": (
                "provider_usage" if response.cost_cny is not None
                else "router_estimate" if actual_cost is not None else "unavailable"
            ),
        }
        if adapter_name and adapter_name != response.adapter:
            record["adapter_ref"] = adapter_name
        if routing is not None:
            record["routing"] = routing.to_dict()
        with self._lock:
            self.on_call(record)

    # ---------- 主入口 ----------

    def chat(
        self,
        capability: str,
        messages: list[dict],
        json_schema: dict | None = None,
        validator: type[BaseModel] | None = None,
        max_retries: int = 0,
        degrade_to: Callable[[], dict] | None = None,
        adapter: str | None = None,
        allow_fallback: bool = True,
        **kwargs: Any,
    ) -> tuple[dict | None, ModelResponse]:
        """调用模型并校验结构化输出。

        ``max_retries`` 为兼容旧调用点保留，但不会重发任何已到达供应商的请求。因
        超时、5xx 或 200 响应校验失败时状态均不确定，直接停止链路，交由显式规则降级。
        非歧义的 4xx 可以切换到已配置的另一个适配器；这不是对同一调用的重试。
        """
        del max_retries
        if capability not in [c.value for c in Capability]:
            raise SdaValidationError(f"未知能力标签: {capability}")
        request = ModelRequest(
            messages=messages,
            capability=capability,
            json_schema=json_schema,
            metadata=kwargs.pop("metadata", {}),
            **{k: v for k, v in kwargs.items() if k in ModelRequest.__dataclass_fields__},
        )
        reserved_tokens = _estimate_tokens(request.messages) + request.max_tokens
        chain, decision = self._route_chain(
            capability, adapter, allow_fallback, estimated_tokens=reserved_tokens
        )
        if not chain:
            raise ModelUnavailableError("没有可用的模型适配器")

        # 缓存命中没有新供应商调用，不能因当前预算耗尽而拒绝。
        cache_adapter = adapter or chain[0][0]
        if chain[0][0].startswith("personal_"):
            cache_adapter = chain[0][0]
        if self.cache is not None:
            with self._lock:
                cached = self.cache.get(self._cache_key(request, cache_adapter))
            if cached is not None:
                cached_payload = {**cached, "cache_hit": True, "cost_cny": 0.0}
                cached_response = ModelResponse(**cached_payload)
                return cached_response.parsed, cached_response

        reserved_cost = decision.estimated_cost_cny if decision is not None else 0.0
        self._reserve_budget(reserved_tokens, reserved_cost)
        last_error: Exception | None = None
        last_adapter_name = "none"
        last_adapter: ModelAdapter | None = None
        try:
            for adapter_name, adapter_obj in chain:
                last_adapter_name, last_adapter = adapter_name, adapter_obj
                outcome = self._attempt_chat(
                    adapter_obj, adapter_name, request, json_schema, validator, decision
                )
                if isinstance(outcome, ModelResponse):
                    if adapter_name != chain[0][0]:
                        outcome.degraded = True
                    return outcome.parsed, outcome
                last_error = outcome
                from senta.models.retry import is_switchable_error
                switchable, _ = is_switchable_error(outcome)
                # One alternative text endpoint, never rerun a successful but invalid answer.
                ambiguous_text = (
                    self.allow_ambiguous_text_fallback and allow_fallback and _ambiguous(outcome)
                    and not (getattr(outcome, "details", {}) or {}).get("recorded")
                )
                if not switchable and not ambiguous_text:
                    break

            # 校验失败已按真实 usage 单独记录；规则降级仍需单独标记为 rule 结果。
            if degrade_to is not None:
                fallback = degrade_to()
                degraded = ModelResponse(
                    content=json.dumps(fallback, ensure_ascii=False),
                    parsed=fallback,
                    adapter="degraded",
                    provider="rule",
                    model="rule-fallback",
                    degraded=True,
                    cost_cny=0.0,
                )
                self._record(request, degraded, "degraded", error=last_error, routing=decision)
                return degraded.parsed, degraded

            if not (isinstance(last_error, ModelUnavailableError) and last_error.details.get("recorded")):
                failure = ModelResponse(
                    content="",
                    adapter=last_adapter_name,
                    provider=str(getattr(last_adapter, "provider_name", "")),
                    model=str(getattr(last_adapter, "chat_model", "")),
                    cost_cny=0.0,
                )
                self._record(request, failure, "failed", error=last_error, routing=decision,
                             adapter_name=last_adapter_name)
            if isinstance(last_error, ModelUnavailableError):
                # 适配器的消息和 details 已按供应商边界脱敏；保留它让审议分支如实记录
                # "端点不可达" 等受控原因，而不把原始 HTTP 异常或响应体向上泄露。
                raise _safe_model_error(last_error) from last_error
            raise ModelUnavailableError("所有适配器均未产生可验证的响应") from last_error
        finally:
            self._release_budget(reserved_tokens, reserved_cost)

    def _attempt_chat(
        self,
        adapter_obj: ModelAdapter,
        adapter_name: str,
        request: ModelRequest,
        json_schema: dict | None,
        validator: type[BaseModel] | None,
        decision: RouteDecision | None,
    ) -> ModelResponse | Exception:
        """单次适配器调用。成功 200 响应绝不因解析/验证失败再次付费重发。"""
        started = time.monotonic()
        try:
            response = adapter_obj.chat(request)
            response.latency_ms = response.latency_ms or int((time.monotonic() - started) * 1000)
            if self.router is not None:
                self.router.observe(adapter_name, response.latency_ms)
            if request.json_schema is not None:
                parsed = self._parse_and_validate(response, json_schema, validator)
                if parsed is None:
                    # 响应已经从供应商返回，先准确记账，再停止；不可悄悄纠正后重投。
                    with self._lock:
                        self._account(response, adapter_name)
                    validation_error = ModelUnavailableError(
                        "模型已返回但结构化输出未通过校验，未自动重试",
                        details={"ambiguous": True, "recorded": True},
                    )
                    self._record(request, response, "invalid_response", error=validation_error,
                                 routing=decision, adapter_name=adapter_name)
                    return validation_error
                response.parsed = parsed
            with self._lock:
                self._account(response, adapter_name)
            self._record(request, response, "succeeded", routing=decision, adapter_name=adapter_name)
            if self.cache is not None:
                with self._lock:
                    self.cache.set(self._cache_key(request, adapter_name), self._response_payload(response))
            return response
        except ModelUnavailableError as exc:
            return exc
        except Exception as exc:
            # 异常来源不明，按不确定调用处理，且不回显异常内容。
            return ModelUnavailableError(
                "模型适配器出现未分类错误，结果状态不确定，已停止自动重试",
                details={"ambiguous": True, "exception_type": type(exc).__name__},
            )

    def vision(
        self,
        messages: list[dict],
        images: list[str],
        json_schema: dict | None = None,
        validator: type[BaseModel] | None = None,
        max_retries: int = 0,
        degrade_to: Callable[[], dict] | None = None,
        **kwargs: Any,
    ) -> ModelResponse:
        """视觉调用遵从与 chat 相同的预留和不确定响应不重试规则。"""
        del max_retries
        request = ModelRequest(
            messages=messages,
            images=images,
            capability=Capability.VISION.value,
            json_schema=json_schema,
            max_tokens=int(kwargs.pop("max_tokens", 1024)),
            metadata=kwargs.pop("metadata", {}),
        )
        reserved_tokens = _estimate_tokens(messages) + request.max_tokens
        chain, decision = self._route_chain(Capability.VISION.value, None, True, reserved_tokens)
        if not chain:
            raise ModelUnavailableError("没有可用的视觉模型适配器")
        reserved_cost = decision.estimated_cost_cny if decision is not None else 0.0
        self._reserve_budget(reserved_tokens, reserved_cost)
        last_error: Exception | None = None
        try:
            for adapter_name, adapter_obj in chain:
                try:
                    response = adapter_obj.vision(request)
                    if request.json_schema is not None:
                        parsed = self._parse_and_validate(response, request.json_schema, validator)
                        if parsed is None:
                            with self._lock:
                                self._account(response, adapter_name)
                            last_error = ModelUnavailableError(
                                "视觉模型已返回但结构化输出未通过校验，未自动重试",
                                details={"ambiguous": True, "recorded": True},
                            )
                            self._record(request, response, "invalid_response", error=last_error,
                                         routing=decision, adapter_name=adapter_name)
                            break
                        response.parsed = parsed
                    with self._lock:
                        self._account(response, adapter_name)
                    self._record(request, response, "succeeded", routing=decision, adapter_name=adapter_name)
                    return response
                except (ModelUnavailableError, NotImplementedError) as exc:
                    last_error = exc
                    if _ambiguous(exc):
                        break
            if degrade_to is not None:
                fallback = degrade_to()
                degraded = ModelResponse(content=json.dumps(fallback, ensure_ascii=False), parsed=fallback,
                                         adapter="degraded", provider="rule", model="rule-fallback",
                                         degraded=True, cost_cny=0.0)
                self._record(request, degraded, "degraded", error=last_error, routing=decision)
                return degraded
            raise ModelUnavailableError("所有视觉适配器均失败") from last_error
        finally:
            self._release_budget(reserved_tokens, reserved_cost)

    def speech_to_text(
        self,
        messages: list[dict],
        audio: list[str],
        json_schema: dict | None = None,
        validator: type[BaseModel] | None = None,
        max_retries: int = 0,
        degrade_to: Callable[[], dict] | None = None,
        **kwargs: Any,
    ) -> ModelResponse:
        """语音调用遵从与 chat 相同的预留和不确定响应不重试规则。"""
        del max_retries
        request = ModelRequest(
            messages=messages,
            audio=audio,
            capability=Capability.SPEECH.value,
            json_schema=json_schema,
            max_tokens=int(kwargs.pop("max_tokens", 1024)),
            metadata=kwargs.pop("metadata", {}),
        )
        reserved_tokens = _estimate_tokens(messages) + request.max_tokens
        chain, decision = self._route_chain(Capability.SPEECH.value, None, True, reserved_tokens)
        if not chain:
            raise ModelUnavailableError("没有可用的语音适配器")
        reserved_cost = decision.estimated_cost_cny if decision is not None else 0.0
        self._reserve_budget(reserved_tokens, reserved_cost)
        last_error: Exception | None = None
        try:
            for adapter_name, adapter_obj in chain:
                try:
                    response = adapter_obj.speech_to_text(request)
                    if request.json_schema is not None:
                        parsed = self._parse_and_validate(response, request.json_schema, validator)
                        if parsed is None:
                            with self._lock:
                                self._account(response, adapter_name)
                            last_error = ModelUnavailableError(
                                "语音模型已返回但结构化输出未通过校验，未自动重试",
                                details={"ambiguous": True, "recorded": True},
                            )
                            self._record(request, response, "invalid_response", error=last_error,
                                         routing=decision, adapter_name=adapter_name)
                            break
                        response.parsed = parsed
                    with self._lock:
                        self._account(response, adapter_name)
                    self._record(request, response, "succeeded", routing=decision, adapter_name=adapter_name)
                    return response
                except (ModelUnavailableError, NotImplementedError) as exc:
                    last_error = exc
                    if _ambiguous(exc):
                        break
            if degrade_to is not None:
                fallback = degrade_to()
                degraded = ModelResponse(content=json.dumps(fallback, ensure_ascii=False), parsed=fallback,
                                         adapter="degraded", provider="rule", model="rule-fallback",
                                         degraded=True, cost_cny=0.0)
                self._record(request, degraded, "degraded", error=last_error, routing=decision)
                return degraded
            raise ModelUnavailableError("所有语音适配器均失败") from last_error
        finally:
            self._release_budget(reserved_tokens, reserved_cost)

    def embed(self, texts: list[str]) -> list[list[float]]:
        for adapter in self._adapter_chain(Capability.EMBEDDING.value):
            try:
                return adapter.embed(texts)
            except (ModelUnavailableError, NotImplementedError):
                continue
        raise ModelUnavailableError("无可用的嵌入适配器")

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        for adapter in self._adapter_chain(Capability.RERANK.value):
            try:
                return adapter.rerank(query, documents)
            except (ModelUnavailableError, NotImplementedError):
                continue
        raise ModelUnavailableError("无可用的重排适配器")

    # ---------- 内部 ----------

    def _account(self, response: ModelResponse, adapter_name: str | None = None) -> None:
        self._tokens_today += response.input_tokens + response.output_tokens
        cost = self._response_cost_cny(response, adapter_name or response.adapter)
        if cost is not None:
            self._cost_month_cny += cost

    @staticmethod
    def _response_payload(response: ModelResponse) -> dict:
        return {
            "content": response.content,
            "parsed": response.parsed,
            "model": response.model,
            "adapter": response.adapter,
            "provider": response.provider,
            "input_tokens": response.input_tokens,
            "output_tokens": response.output_tokens,
            "input_cached_tokens": response.input_cached_tokens,
            "input_cache_write_tokens": response.input_cache_write_tokens,
            "reasoning_tokens": response.reasoning_tokens,
            "cost_cny": response.cost_cny,
            "latency_ms": response.latency_ms,
            "degraded": response.degraded,
            "raw": response.raw,
        }

    @staticmethod
    def _parse_and_validate(
        response: ModelResponse, json_schema: dict | None, validator: type[BaseModel] | None
    ) -> dict | None:
        # 保留对非严格供应商常见 Markdown fence 的容错；绝不从 reasoning_content 取 JSON。
        text = response.content.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if len(lines) >= 3 and lines[-1].strip().startswith("```"):
                text = "\n".join(lines[1:-1]).strip()
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            return None
        if not isinstance(data, dict):
            return None
        if validator is not None:
            try:
                return validator.model_validate(data).model_dump(mode="json")
            except ValidationError:
                return None
        return data
