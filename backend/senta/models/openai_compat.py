"""OpenAI 兼容协议适配器，并为 DeepSeek 与 Kimi 处理已核实的差异。

业务代码只使用能力标签；供应商名、端点、密钥和费率仅由服务端配置提供。
本模块不读取环境变量，也不输出请求头、密钥、思维链或完整原始响应。
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx

from senta.core.errors import ModelUnavailableError
from senta.models.base import ModelAdapter, ModelRequest, ModelResponse

_DEEPSEEK_REASONING = {"none", "low", "high", "max"}
_KIMI_REASONING = {"low", "high", "max"}
_REASONING_CAPABILITIES = {"deep_reasoning", "review"}


class OpenAICompatAdapter(ModelAdapter):
    """Chat Completions 适配器。

    ``request_profile`` 只影响已验证的供应商协议细节：
    - ``deepseek``：使用 ``max_tokens`` 和可开关 ``thinking``；
    - ``kimi``：不发送固定的采样参数，使用 ``max_completion_tokens`` 和顶层
      ``reasoning_effort``；
    - ``generic``：保持历史 OpenAI-compatible 形状。
    """

    name = "openai_compat"
    supports = {
        "fast_chat", "structured_extract", "long_context", "deep_reasoning",
        "review", "tool_calling", "low_cost", "embedding", "vision",
    }

    def __init__(
        self,
        base_url: str,
        api_key: str,
        chat_model: str,
        vision_model: str = "",
        embedding_model: str = "",
        timeout_seconds: int = 60,
        *,
        provider_name: str = "openai_compat_endpoint",
        adapter_name: str = "",
        request_profile: str = "generic",
        reasoning_effort: str = "",
        pricing: dict[str, Any] | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        if not api_key:
            raise ModelUnavailableError("未配置模型供应商 API Key")
        if not base_url:
            raise ModelUnavailableError("未配置模型供应商 base URL")
        if not chat_model:
            raise ModelUnavailableError("未配置模型供应商 chat_model")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.chat_model = chat_model
        self.vision_model = vision_model
        self.embedding_model = embedding_model
        self.timeout = timeout_seconds
        self.provider_name = provider_name
        self.name = adapter_name or type(self).name
        self.request_profile = request_profile.lower().strip() or "generic"
        self.reasoning_effort = reasoning_effort.lower().strip()
        self.pricing = dict(pricing or {})
        self.transport = transport

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}

    def _client(self) -> httpx.Client:
        kwargs: dict[str, Any] = {"timeout": self.timeout}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return httpx.Client(**kwargs)

    def _error(
        self,
        message: str,
        *,
        status_code: int | None = None,
        ambiguous: bool = False,
    ) -> ModelUnavailableError:
        """生成可审计但不泄露响应体、URL 查询或凭据的供应商错误。"""
        details: dict[str, Any] = {"provider": self.provider_name, "ambiguous": ambiguous}
        if status_code is not None:
            details["status_code"] = status_code
        return ModelUnavailableError(message, details=details)

    def _post_json(self, path: str, payload: dict[str, Any], operation: str) -> dict[str, Any]:
        try:
            with self._client() as client:
                response = client.post(f"{self.base_url}{path}", headers=self._headers(), json=payload)
        except httpx.TimeoutException as exc:
            raise self._error(
                f"{operation} 请求超时，结果状态不确定，已停止自动重试",
                ambiguous=True,
            ) from exc
        except httpx.RequestError as exc:
            raise self._error(
                f"{operation} 网络请求失败，结果状态不确定，已停止自动重试",
                ambiguous=True,
            ) from exc

        if response.is_error:
            # 5xx 可能在服务端已经开始执行；不要自动转投另一个收费端点。
            raise self._error(
                f"{operation} 返回 HTTP {response.status_code}",
                status_code=response.status_code,
                ambiguous=response.status_code >= 500,
            )
        try:
            data = response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise self._error(f"{operation} 返回的不是合法 JSON", ambiguous=True) from exc
        if not isinstance(data, dict):
            raise self._error(f"{operation} 返回 JSON 顶层不是对象", ambiguous=True)
        return data

    @staticmethod
    def _usage_int(value: Any) -> int:
        """供应商 usage 缺失或异常时保守记为 0，不让响应解析崩溃。"""
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return 0

    def _usage(self, data: dict[str, Any]) -> dict[str, int]:
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        prompt_details = usage.get("prompt_tokens_details")
        prompt_details = prompt_details if isinstance(prompt_details, dict) else {}
        completion_details = usage.get("completion_tokens_details")
        completion_details = completion_details if isinstance(completion_details, dict) else {}
        cached = self._usage_int(prompt_details.get("cached_tokens", usage.get("cached_tokens", 0)))
        cache_write = self._usage_int(prompt_details.get("cache_write_tokens", 0))
        prompt = self._usage_int(usage.get("prompt_tokens", 0))
        # Kimi 文档保证这三类互斥；异常服务端值不能把未缓存输入算成负数。
        uncached = max(0, prompt - cached - cache_write)
        return {
            "prompt_tokens": prompt,
            "completion_tokens": self._usage_int(usage.get("completion_tokens", 0)),
            "cached_tokens": cached,
            "cache_write_tokens": cache_write,
            "uncached_tokens": uncached,
            "reasoning_tokens": self._usage_int(completion_details.get("reasoning_tokens", 0)),
        }

    def _price_per_million_cny(self, kind: str) -> float | None:
        """读取部署侧费率。USD 只有显式给出换算率时才转换为 CNY。"""
        direct = self.pricing.get(f"{kind}_per_million_cny")
        if isinstance(direct, (int, float)) and direct >= 0:
            return float(direct)
        usd = self.pricing.get(f"{kind}_per_million_usd")
        fx = self.pricing.get("usd_to_cny")
        if isinstance(usd, (int, float)) and isinstance(fx, (int, float)) and usd >= 0 and fx > 0:
            return float(usd) * float(fx)
        return None

    def _actual_cost_cny(self, usage: dict[str, int]) -> float | None:
        """以实际响应 usage 计费；费率或换算信息不完整时显式返回未知。"""
        if not usage["prompt_tokens"] and not usage["completion_tokens"]:
            return None
        portions = (
            ("input", usage["uncached_tokens"]),
            ("cached_input", usage["cached_tokens"]),
            ("cache_write", usage["cache_write_tokens"]),
            ("output", usage["completion_tokens"]),
        )
        total = 0.0
        for kind, tokens in portions:
            if not tokens:
                continue
            rate = self._price_per_million_cny(kind)
            if rate is None:
                return None
            total += tokens * rate / 1_000_000
        return round(total, 8)

    def _reasoning_effort(self, request: ModelRequest, allowed: set[str], default: str) -> str:
        requested = request.metadata.get("reasoning_effort", self.reasoning_effort or default)
        effort = str(requested or default).lower()
        if effort not in allowed:
            raise self._error("请求包含该模型不支持的 reasoning_effort", ambiguous=False)
        return effort

    def _validate_max_tokens(self, request: ModelRequest, limit: int) -> None:
        if not isinstance(request.max_tokens, int) or isinstance(request.max_tokens, bool):
            raise self._error("max_tokens 必须为正整数", ambiguous=False)
        if not 1 <= request.max_tokens <= limit:
            raise self._error(
                f"max_tokens 超出该模型允许范围（1–{limit}）",
                ambiguous=False,
            )

    @staticmethod
    def _structured_system_message(schema: dict) -> dict[str, str]:
        schema_hint = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        return {
            "role": "system",
            "content": f"只输出符合以下 JSON Schema 的 JSON，不要输出其他内容：{schema_hint}",
        }

    def _chat_payload(self, request: ModelRequest, model: str | None = None) -> dict[str, Any]:
        messages = list(request.messages)
        selected_model = model or self.chat_model
        if request.json_schema is not None:
            messages = [self._structured_system_message(request.json_schema), *messages]

        if self.request_profile == "kimi":
            # K3.1 Pro 的 temperature/top_p/n/penalties 均是固定值；显式传默认外的
            # temperature 会被拒绝，因此不能沿用 ModelRequest 的 0.2 默认值。
            self._validate_max_tokens(request, 1_048_576)
            payload: dict[str, Any] = {
                "model": selected_model,
                "messages": messages,
                "max_completion_tokens": request.max_tokens,
                "reasoning_effort": self._reasoning_effort(request, _KIMI_REASONING, "max"),
            }
            if request.json_schema is not None:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "senta_response",
                        "strict": True,
                        "schema": request.json_schema,
                    },
                }
            return payload

        if self.request_profile == "deepseek":
            self._validate_max_tokens(request, 393_216)
            payload = {
                "model": selected_model,
                "messages": messages,
                "max_tokens": request.max_tokens,
            }
            if request.capability in _REASONING_CAPABILITIES:
                payload["thinking"] = {"type": "enabled"}
                payload["reasoning_effort"] = self._reasoning_effort(
                    request, _DEEPSEEK_REASONING - {"none"}, "high"
                )
            else:
                payload["thinking"] = {"type": "disabled"}
            if request.json_schema is not None:
                # DeepSeek Chat Completions 官方契约为 json_object，而非 json_schema。
                payload["response_format"] = {"type": "json_object"}
            return payload

        payload = {
            "model": selected_model,
            "messages": messages,
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
        }
        if request.json_schema is not None:
            payload["response_format"] = {"type": "json_object"}
        return payload

    def _response_from_chat(self, data: dict[str, Any], fallback_model: str, started: float) -> ModelResponse:
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise self._error("模型响应缺少 choices[0]", ambiguous=True)
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise self._error("模型响应缺少 assistant message", ambiguous=True)
        content = message.get("content")
        if not isinstance(content, str):
            # 当前 SDA 网关没有工具执行循环；不能把 tool_calls 伪装成文本响应。
            raise self._error("模型响应不含文本 content，当前调用不支持工具循环", ambiguous=True)
        usage = self._usage(data)
        return ModelResponse(
            content=content,
            model=str(data.get("model") or fallback_model),
            adapter=self.name,
            provider=self.provider_name,
            input_tokens=usage["prompt_tokens"],
            output_tokens=usage["completion_tokens"],
            input_cached_tokens=usage["cached_tokens"],
            input_cache_write_tokens=usage["cache_write_tokens"],
            reasoning_tokens=usage["reasoning_tokens"],
            cost_cny=self._actual_cost_cny(usage),
            latency_ms=int((time.monotonic() - started) * 1000),
            raw={
                "request_id": str(data.get("id") or ""),
                "finish_reason": str(choice.get("finish_reason") or ""),
            },
        )

    def chat(self, request: ModelRequest) -> ModelResponse:
        started = time.monotonic()
        data = self._post_json("/chat/completions", self._chat_payload(request), "模型聊天调用")
        return self._response_from_chat(data, self.chat_model, started)

    def vision(self, request: ModelRequest) -> ModelResponse:
        if not self.vision_model:
            raise self._error("未配置视觉模型", ambiguous=False)
        content: list[dict[str, Any]] = [
            {"type": "text", "text": request.messages[-1].get("content", "") if request.messages else ""}
        ]
        for image in request.images:
            content.append({"type": "image_url", "image_url": {"url": image}})
        vision_request = ModelRequest(
            messages=[{"role": "user", "content": content}],
            capability="vision",
            max_tokens=request.max_tokens,
            metadata=request.metadata,
        )
        # 视觉模型如与 chat model 不同，复用已验证的供应商参数形状，仅在本次 payload 替换模型 ID。
        started = time.monotonic()
        data = self._post_json(
            "/chat/completions", self._chat_payload(vision_request, model=self.vision_model), "视觉模型调用"
        )
        return self._response_from_chat(data, self.vision_model, started)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not self.embedding_model:
            raise self._error("未配置嵌入模型", ambiguous=False)
        data = self._post_json(
            "/embeddings", {"model": self.embedding_model, "input": texts}, "嵌入模型调用"
        )
        items = data.get("data")
        if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
            raise self._error("嵌入模型响应缺少 data", ambiguous=True)
        try:
            return [item["embedding"] for item in items]
        except KeyError as exc:
            raise self._error("嵌入模型响应缺少 embedding", ambiguous=True) from exc

    def speech_to_text(self, request: ModelRequest) -> ModelResponse:
        # DeepSeek/Kimi 文本模型不在此处冒充语音模型；语音仅经 isolation.voice 的通道处理。
        if self.request_profile in {"deepseek", "kimi"}:
            raise self._error("文本模型适配器不提供语音转写，请使用隔离语音通道", ambiguous=False)
        if not request.audio:
            raise self._error("未提供音频输入", ambiguous=False)
        import base64
        import io

        try:
            header, encoded = request.audio[0].split(",", 1)
            raw = base64.b64decode(encoded, validate=True)
            mime = header.split(";")[0].removeprefix("data:") or "audio/wav"
        except (ValueError, TypeError) as exc:
            raise self._error("音频 data URL 解析失败", ambiguous=False) from exc
        filename = "audio.wav" if "wav" in mime else "audio.mp3"
        started = time.monotonic()
        try:
            with self._client() as client:
                response = client.post(
                    f"{self.base_url}/audio/transcriptions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    files={"file": (filename, io.BytesIO(raw), mime)},
                    data={"model": self.chat_model, "response_format": "json"},
                )
        except httpx.TimeoutException as exc:
            raise self._error("语音转写请求超时，结果状态不确定，已停止自动重试", ambiguous=True) from exc
        except httpx.RequestError as exc:
            raise self._error("语音转写网络请求失败，结果状态不确定，已停止自动重试", ambiguous=True) from exc
        if response.is_error:
            raise self._error(
                f"语音转写返回 HTTP {response.status_code}",
                status_code=response.status_code,
                ambiguous=response.status_code >= 500,
            )
        try:
            data = response.json()
        except (json.JSONDecodeError, ValueError) as exc:
            raise self._error("语音转写返回的不是合法 JSON", ambiguous=True) from exc
        text = data.get("text") if isinstance(data, dict) else None
        if not isinstance(text, str):
            raise self._error("语音转写响应缺少 text", ambiguous=True)
        return ModelResponse(
            content=text,
            model=self.chat_model,
            adapter=self.name,
            provider=self.provider_name,
            latency_ms=int((time.monotonic() - started) * 1000),
            raw={"request_id": str(data.get("id") or "")},
        )
