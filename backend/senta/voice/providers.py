"""语音 provider 适配（1.0.17，SDA-VOICE-001）：本地/云端通道接入。

本地通道：WhisperVoiceProvider 包 WhisperSpeechAdapter（faster-whisper 进程级共享引擎）。
云端通道：GatewayVoiceProvider 经 ModelGateway 调 speech 能力（供应商不可见）。

诚实口径（写进最终报告）：
    - 本地 faster-whisper 通道：引擎可用时真实转写；引擎缺失时显式降级并记录原因。
    - 云端通道（豆包/腾讯云/阿里云/Gemini 等）：仅协议级接入，本轮无真实供应商
      联调数据，测试全部走 MockProvider——不得表述为"原生语音已完成"。
"""

from __future__ import annotations

import base64

from senta.evidence.speech import WhisperSpeechAdapter
from senta.voice.pipeline import TranscriptResult


class WhisperVoiceProvider:
    """本地 faster-whisper 通道（SpeechProvider 协议）。"""

    name = "faster-whisper"
    channel = "local"

    def __init__(self, adapter: WhisperSpeechAdapter | None = None) -> None:
        self._adapter = adapter or WhisperSpeechAdapter()

    @property
    def available(self) -> bool:
        try:
            return bool(self._adapter.engine.available())
        except Exception:
            return False

    def transcribe(self, audio: bytes, language: str = "") -> TranscriptResult:
        analysis = self._adapter.analyze_detailed(audio)
        if analysis.meta.get("degraded"):
            reason = analysis.meta.get("degrade_reason", "本地引擎不可用")
            return TranscriptResult(
                text="", language=language, confidence=0.0,
                provider=self.name, channel=self.channel,
                segments=[{"degrade_reason": reason}],
            )
        segments = [
            {
                "start": round(float(s.start), 3),
                "end": round(float(s.end), 3),
                "text": s.text,
                "confidence": s.confidence,
                "words": [dict(w) for w in (s.words or [])],
            }
            for s in analysis.segments
        ]
        confidences = [s.confidence for s in analysis.segments if s.confidence > 0]
        confidence = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
        return TranscriptResult(
            text=analysis.text,
            language=analysis.meta.get("language") or language,
            confidence=confidence,
            segments=segments,
            provider=self.name,
            channel=self.channel,
        )


class GatewayVoiceProvider:
    """云端通道：经 ModelGateway 调 speech 能力（SpeechProvider 协议）。

    供应商不写死：网关按配置路由到豆包/腾讯云/阿里云/Gemini 等；
    结构化输出走 SpeechAnalysisResult 校验，失败显式降级不静默。
    """

    name = "gateway"
    channel = "cloud"

    def __init__(self, gateway) -> None:
        self.gateway = gateway

    def transcribe(self, audio: bytes, language: str = "") -> TranscriptResult:
        from senta.core.errors import ModelUnavailableError
        from senta.evidence.speech import SpeechAnalysisResult

        data_url = f"data:audio/wav;base64,{base64.b64encode(audio).decode('ascii')}"
        try:
            response = self.gateway.speech_to_text(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是语音转写模型。只输出 JSON：{segments:[{start,end,text,"
                            "speaker,confidence}],language}。时间单位秒；保守：听不清的段不要猜。"
                        ),
                    },
                    {"role": "user", "content": "转写这段音频，输出时间段与文本，JSON 格式。"},
                ],
                audio=[data_url],
                json_schema=SpeechAnalysisResult.model_json_schema(),
                validator=SpeechAnalysisResult,
            )
        except ModelUnavailableError as exc:
            return TranscriptResult(
                text="", language=language, confidence=0.0,
                provider=self.name, channel=self.channel,
                segments=[{"degrade_reason": str(exc)}],
            )
        parsed = response.parsed or {}
        segments = [
            {
                "start": round(float(s.get("start", 0.0)), 3),
                "end": round(float(s.get("end", 0.0)), 3),
                "text": str(s.get("text", "")),
                "confidence": float(s.get("confidence", 0.0)),
            }
            for s in parsed.get("segments", [])
        ]
        confidences = [s["confidence"] for s in segments if s["confidence"] > 0]
        confidence = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
        text = "".join(s["text"] for s in segments)
        return TranscriptResult(
            text=text,
            language=parsed.get("language") or language,
            confidence=confidence,
            segments=segments,
            provider=self.name,
            channel=self.channel,
        )
