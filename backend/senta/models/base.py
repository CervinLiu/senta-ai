"""ModelAdapter 协议与请求/响应结构。

适配器只认识端点与协议，业务只认识能力标签。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class ModelRequest:
    messages: list[dict]                      # OpenAI 风格 [{"role":..., "content":...}]
    capability: str = "fast_chat"
    temperature: float = 0.2
    max_tokens: int = 1024
    # 结构化输出：pydantic 模型类或 JSON Schema dict
    json_schema: dict | None = None
    prompt_template_version: str = "1.0"
    # 图像输入（base64 data URL 列表），供 VisionAdapter
    images: list[str] = field(default_factory=list)
    # 音频输入（base64 data URL 列表），供 SpeechAdapter
    audio: list[str] = field(default_factory=list)
    metadata: dict = field(default_factory=dict)


@dataclass
class ModelResponse:
    content: str
    parsed: dict | None = None                # 结构化输出校验后的 dict
    model: str = ""
    adapter: str = ""
    provider: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    # 供应商返回的实际 usage 细目。推理 token 已计入 output_tokens，不得二次累加。
    input_cached_tokens: int = 0
    input_cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    # 基于实际 usage 和部署配置费率计算；无完整费率时为 None，绝不伪造为零成本。
    cost_cny: float | None = None
    latency_ms: int = 0
    cache_hit: bool = False
    degraded: bool = False                    # 是否为降级结果
    # 仅保存无敏感内容的响应元数据（如请求 ID、finish_reason），不保存思维链。
    raw: dict = field(default_factory=dict)


class ModelAdapter(ABC):
    """所有模型适配器基类。Mock/本地/真实供应商均实现本协议。"""

    name: str = "abstract"
    supports: set[str] = set()

    @abstractmethod
    def chat(self, request: ModelRequest) -> ModelResponse: ...

    def vision(self, request: ModelRequest) -> ModelResponse:
        raise NotImplementedError(f"{self.name} 不支持 vision")

    def speech_to_text(self, request: ModelRequest) -> ModelResponse:
        raise NotImplementedError(f"{self.name} 不支持 speech")

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotImplementedError(f"{self.name} 不支持 embedding")

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        raise NotImplementedError(f"{self.name} 不支持 rerank")
