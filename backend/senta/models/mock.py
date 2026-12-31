"""MockAdapter：无网络测试与比赛断网演示的确定性模型。

- chat：返回脚本化响应（按能力/提示关键词匹配），未命中时返回安全降级文本；
- 结构化请求：返回脚本化 JSON；解析失败由网关重试/降级；
- vision/embedding：返回确定性占位结果（版面/向量），保证离线链路可跑通。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from senta.models.base import ModelAdapter, ModelRequest, ModelResponse


class MockAdapter(ModelAdapter):
    name = "mock"
    supports = {"fast_chat", "structured_extract", "long_context", "deep_reasoning",
                "vision", "speech", "review", "tool_calling", "low_cost", "local_only"}

    def __init__(self, scripts: dict[str, Any] | None = None) -> None:
        # scripts: {"chat": {"关键词": "响应"}, "structured": {"关键词": {...}}}
        self.scripts = scripts or {}

    def chat(self, request: ModelRequest) -> ModelResponse:
        prompt = "\n".join(m.get("content", "") for m in request.messages)
        content = self._match(self.scripts.get("chat", {}), prompt)
        if content is None:
            # 未命中脚本：安全降级文本（契约行为）——绝不返回 None 让调用方崩溃
            content = f"（离线 Mock 响应：未命中脚本，回显 prompt 前 80 字符：{prompt[:80]}）"
        parsed = None
        if request.json_schema is not None:
            scripted = self._match(self.scripts.get("structured", {}), prompt)
            if isinstance(scripted, dict):
                parsed = scripted
                content = json.dumps(scripted, ensure_ascii=False)
            else:
                content = json.dumps(
                    {"note": "mock-structured-fallback", "prompt_echo": prompt[:200]},
                    ensure_ascii=False,
                )
        return ModelResponse(
            content=content,
            parsed=parsed,
            model="mock-chat-1",
            adapter=self.name,
            provider="mock",
            input_tokens=max(1, len(prompt) // 4),
            output_tokens=max(1, len(content) // 4),
        )

    def vision(self, request: ModelRequest) -> ModelResponse:
        # 确定性结构化版面占位：覆盖 text_block/table/chart/flowchart/关系，
        # 保证离线链路（含视觉结构化合并与演示）可跑通。
        image_count = len(request.images)
        result = {
            "regions": [
                {
                    "region_id": "mock-r1",
                    "kind": "text_block",
                    "bbox": [0.05, 0.05, 0.9, 0.12],
                    "text": "（离线 Mock 视觉结果：标题文本块）",
                    "confidence": 0.5,
                },
                {
                    "region_id": "mock-r2",
                    "kind": "table",
                    "bbox": [0.05, 0.25, 0.9, 0.3],
                    "table": [["项目", "预算"], ["场地", "800"], ["物料", "400"]],
                    "confidence": 0.5,
                },
                {
                    "region_id": "mock-r3",
                    "kind": "chart",
                    "bbox": [0.05, 0.6, 0.9, 0.3],
                    "text": "预算分布",
                    "relations": [
                        {"type": "label", "text": "预算分布"},
                        {"type": "bar", "bbox": [0.1, 0.7, 0.1, 0.15], "height_rank": 2},
                        {"type": "bar", "bbox": [0.3, 0.75, 0.1, 0.1], "height_rank": 1},
                    ],
                    "confidence": 0.5,
                },
                {
                    "region_id": "mock-r4",
                    "kind": "flowchart",
                    "bbox": [0.05, 0.9, 0.9, 0.08],
                    "relations": [
                        {"type": "connector", "from": "shape-1", "to": "shape-2", "orientation": "h"}
                    ],
                    "confidence": 0.5,
                },
            ],
            "image_count": image_count,
        }
        return ModelResponse(
            content=json.dumps(result, ensure_ascii=False),
            parsed=result,
            model="mock-vision-1",
            adapter=self.name,
            provider="mock",
            input_tokens=image_count * 100,
            output_tokens=120,
        )

    def speech_to_text(self, request: ModelRequest) -> ModelResponse:
        # 确定性结构化占位转写（演示用；provider=mock，绝不充当证据主干，见 SpeechAnalyzer D-042）
        segments = [
            {
                "start": 0.0, "end": 2.4, "text": "预算一万二，含保险。",
                "speaker": None, "confidence": 0.9,
                "words": [
                    {"start": 0.0, "end": 0.8, "word": "预算"},
                    {"start": 0.8, "end": 1.6, "word": "一万二"},
                    {"start": 1.6, "end": 2.4, "word": "含保险"},
                ],
            },
            {
                "start": 2.6, "end": 4.9, "text": "场地费另算，周五前确认。",
                "speaker": None, "confidence": 0.85,
                "words": [
                    {"start": 2.6, "end": 3.4, "word": "场地费"},
                    {"start": 3.4, "end": 4.1, "word": "另算"},
                    {"start": 4.1, "end": 4.9, "word": "周五前确认"},
                ],
            },
        ]
        result = {"segments": segments, "language": "zh"}
        return ModelResponse(
            content=json.dumps(result, ensure_ascii=False),
            parsed=result,
            model="mock-speech-1",
            adapter=self.name,
            provider="mock",
            input_tokens=100,
            output_tokens=60,
        )

    def embed(self, texts: list[str]) -> list[list[float]]:
        # 确定性伪嵌入：哈希生成 8 维向量（仅供离线检索演示）
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            vectors.append([round(b / 255.0, 4) for b in digest[:8]])
        return vectors

    def rerank(self, query: str, documents: list[str]) -> list[float]:
        # 确定性伪重排：词重叠率
        q_terms = set(query)
        scores = []
        for doc in documents:
            if not doc:
                scores.append(0.0)
                continue
            overlap = sum(1 for ch in q_terms if ch in doc)
            scores.append(round(overlap / max(1, len(q_terms)), 4))
        return scores

    @staticmethod
    def _match(scripts: dict[str, Any], prompt: str) -> Any:
        for keyword, response in scripts.items():
            if keyword in prompt:
                return response
        return None
