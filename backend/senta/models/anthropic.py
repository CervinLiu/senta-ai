"""Anthropic Messages 协议适配器（SDA-MOD-007）：证明"多供应商"不止一种协议。

与 OpenAICompatAdapter 的差异（协议层，不是业务层）：
- 端点 /v1/messages；鉴权 x-api-key + anthropic-version；
- system 提示独立于 messages；max_tokens 必填；
- 视觉为 image block（base64 source），不用 image_url；
- 无 embedding / speech 端点：显式抛 ModelUnavailableError（不静默冒充）。
业务代码只认识能力标签；供应商名只出现在配置与本文件内。
"""

from __future__ import annotations

import json
import time

import httpx

from senta.core.errors import ModelUnavailableError
from senta.models.base import ModelAdapter, ModelRequest, ModelResponse

_API_VERSION = "2023-06-01"


class AnthropicAdapter(ModelAdapter):
    name = "anthropic"
    supports = {"fast_chat", "structured_extract", "long_context", "deep_reasoning",
                "review", "vision"}

    def __init__(
        self,
        base_url: str = "https://api.anthropic.com",
        api_key: str = "",
        chat_model: str = "claude-sonnet-4-5",
        vision_model: str = "",
        timeout_seconds: int = 60,
    ) -> None:
        if not api_key:
            raise ModelUnavailableError("未配置 Anthropic API Key（SDA_ANTHROPIC_API_KEY）")
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.chat_model = chat_model
        self.vision_model = vision_model or chat_model
        self.timeout = timeout_seconds
        self.provider_name = "anthropic"  # 仅记录用

    # ---------- 协议细节 ----------

    def _headers(self) -> dict:
        return {
            "x-api-key": self.api_key,
            "anthropic-version": _API_VERSION,
            "Content-Type": "application/json",
        }

    def _split_system(self, messages: list[dict]) -> tuple[str, list[dict]]:
        """Anthropic 的 system 是顶层字段：从 messages 中抽出并合并。"""
        system_parts = [m.get("content", "") for m in messages if m.get("role") == "system"]
        rest = [m for m in messages if m.get("role") != "system"]
        return "\n\n".join(p for p in system_parts if p), rest

    def _post(self, path: str, payload: dict) -> dict:
        started = time.monotonic()
        try:
            with httpx.Client(timeout=self.timeout) as client:
                resp = client.post(f"{self.base_url}{path}", headers=self._headers(), json=payload)
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPError as exc:
            raise ModelUnavailableError(f"Anthropic 端点调用失败: {exc}") from exc
        finally:
            _ = started  # 延迟由调用方各自计时（保持与 openai_compat 一致的结构）

    # ---------- 能力 ----------

    def chat(self, request: ModelRequest) -> ModelResponse:
        started = time.monotonic()
        system, messages = self._split_system(request.messages)
        payload: dict = {
            "model": self.chat_model,
            "messages": messages,
            "max_tokens": request.max_tokens,
            "temperature": request.temperature,
        }
        if system:
            payload["system"] = system
        if request.json_schema is not None:
            schema_hint = json.dumps(request.json_schema, ensure_ascii=False)
            payload["system"] = (
                f"{system}\n\n只输出符合以下 JSON Schema 的 JSON，不要输出其他内容：{schema_hint}"
            ).strip()
        data = self._post("/v1/messages", payload)
        content = "".join(
            block.get("text", "")
            for block in data.get("content", [])
            if block.get("type") == "text"
        )
        usage = data.get("usage", {})
        return ModelResponse(
            content=content,
            model=data.get("model", self.chat_model),
            adapter=self.name,
            provider=self.provider_name,
            input_tokens=usage.get("input_tokens", 0),
            output_tokens=usage.get("output_tokens", 0),
            latency_ms=int((time.monotonic() - started) * 1000),
        )

    def vision(self, request: ModelRequest) -> ModelResponse:
        started = time.monotonic()
        if not request.images:
            raise ModelUnavailableError("未提供图像输入（request.images 为空）")
        blocks: list[dict] = []
        text = request.messages[-1].get("content", "") if request.messages else ""
        if text:
            blocks.append({"type": "text", "text": text})
        for image in request.images:
            header, encoded = image.split(",", 1)
            media_type = header.split(";")[0].removeprefix("data:") or "image/png"
            blocks.append({
                "type": "image",
                "source": {"type": "base64", "media_type": media_type, "data": encoded},
            })
        payload = {
            "model": self.vision_model,
            "messages": [{"role": "user", "content": blocks}],
            "max_tokens": request.max_tokens,
        }
        data = self._post("/v1/messages", payload)
        content = "".join(
            block.get("text", "")
            for block in data.get("content", [])
            if block.get("type") == "text"
        )
        return ModelResponse(
            content=content, model=self.vision_model, adapter=self.name,
            provider=self.provider_name, latency_ms=int((time.monotonic() - started) * 1000),
            input_tokens=data.get("usage", {}).get("input_tokens", 0),
            output_tokens=data.get("usage", {}).get("output_tokens", 0),
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise ModelUnavailableError("Anthropic 协议无嵌入端点（请用其他供应商的 embedding 适配器）")

    def speech_to_text(self, request: ModelRequest) -> ModelResponse:
        raise ModelUnavailableError("Anthropic 协议无语音转写端点（请用其他供应商的 speech 适配器）")
