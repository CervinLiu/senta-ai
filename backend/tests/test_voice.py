"""语音输入管线测试（1.0.17，SDA-VOICE-001）。

覆盖需求点名的四项语音测试与服务层不变性：
- 语音原始转写和纠正转写分离（raw 一字不改，normalized 带原因列表）
- 低置信度高风险语音要求确认（确认门 + 三态 decision_text）
- 中英混合和日语路由（脚本检测 + 通道路由 + 质量信号升云端）
- 本地/云端 provider 协议接入与显式降级（不静默）
"""

from __future__ import annotations

import struct

import pytest

from senta.evidence.speech import SpeechAnalysis, SpeechSegment, WhisperSpeechAdapter
from senta.models.gateway import ModelGateway
from senta.models.mock import MockAdapter
from senta.voice.pipeline import (
    ConfirmationState,
    TranscriptResult,
    VoiceInputRecord,
    VoicePipeline,
    detect_language,
    energy_vad,
    evaluate_confirmation,
    normalize_transcript,
)
from senta.voice.providers import GatewayVoiceProvider, WhisperVoiceProvider
from senta.voice.router import ChannelConfig, VoiceRouter


class MockSpeechProvider:
    """确定性 Mock 转写器（协议与真实 provider 一致，不写死供应商）。"""

    name = "mock"
    channel = "local"

    def __init__(self, text: str, confidence: float = 0.9,
                 language: str = "", segments: list[dict] | None = None) -> None:
        self._text = text
        self._confidence = confidence
        self._language = language
        self._segments = segments or []

    def transcribe(self, audio: bytes, language: str = "") -> TranscriptResult:
        return TranscriptResult(
            text=self._text, language=self._language or language,
            confidence=self._confidence, is_final=True,
            segments=list(self._segments),
            provider=self.name, channel=self.channel,
        )


class MockStreamingProvider:
    """流式 Mock：两个 partial 一个 final。"""

    name = "mock-stream"
    channel = "local"

    def stream_transcribe(self, audio: bytes, language: str = ""):
        yield TranscriptResult(text="今天开", language="zh", confidence=0.7,
                               is_final=False, provider=self.name, channel=self.channel)
        yield TranscriptResult(text="今天开会", language="zh", confidence=0.8,
                               is_final=False, provider=self.name, channel=self.channel)
        yield TranscriptResult(text="今天开会讨论预算", language="zh", confidence=0.92,
                               is_final=True, provider=self.name, channel=self.channel)


@pytest.fixture
def mock_gateway() -> ModelGateway:
    return ModelGateway({"mock": MockAdapter()}, {"speech": "mock"})


def _pcm(samples: list[int]) -> bytes:
    """PCM16 小端打包。"""
    return struct.pack(f"<{len(samples)}h", *samples)


# ---------- 1 原始/纠正转写分离 ----------

def test_raw_and_normalized_transcripts_separated():
    """原始转写一字不改；规范化另存并带原因列表。"""
    raw = "今天  天气  不错 ，我们去 公园 三 兄弟"
    normalized, reasons = normalize_transcript(raw)
    assert normalized != raw
    assert "  " not in normalized  # 空白压缩
    assert reasons, "规范化必须记录纠正原因"
    # raw 未被就地修改（函数式，无共享可变状态）
    assert raw == "今天  天气  不错 ，我们去 公园 三 兄弟"


def test_record_keeps_three_states_independent():
    """记录层：raw / normalized / confirmed 三态分离，confirmed 不回写 raw。"""
    record = VoiceInputRecord.create(b"\x00\x01", "VI-1")
    record.apply_result(TranscriptResult(
        text="明天 交 汇报 三 页", confidence=0.88, language="zh",
        provider="mock", channel="local"))
    assert record.transcript_raw == "明天 交 汇报 三 页"
    assert record.transcript_normalized != record.transcript_raw
    assert record.correction_reasons
    assert record.transcript_confirmed == ""
    assert record.decision_text() == record.transcript_normalized  # 确认前用规范化版

    record.confirm("明天交汇报三页（用户改订）")
    assert record.transcript_confirmed == "明天交汇报三页（用户改订）"
    assert record.transcript_raw == "明天 交 汇报 三 页"  # raw 仍是原话
    assert record.decision_text() == record.transcript_confirmed  # 确认后用确认版


def test_pipeline_does_not_masquerade_normalized_as_raw():
    """管线产出：raw 与 normalized 均如实落值，audit 可分别追溯。"""
    pipeline = VoicePipeline(provider=MockSpeechProvider("ok  测试 一 下"))
    record = pipeline.transcribe(b"\x00\x01", "VI-2", language="zh")
    assert record.transcript_raw == "ok  测试 一 下"
    assert record.transcript_normalized == "ok 测试 1 下"
    assert any("中文数字替换" in r for r in record.correction_reasons)
    assert record.engine_category.startswith("local_")


# ---------- 2 低置信度 + 高风险 → 确认门 ----------

def test_low_confidence_high_risk_requires_confirmation():
    record = VoiceInputRecord.create(b"\x00\x01", "VI-3")
    record.apply_result(TranscriptResult(text="删除全部数据", confidence=0.42,
                                         language="zh", provider="mock", channel="local"))
    state = evaluate_confirmation(record, risk_level="high")
    assert state == ConfirmationState.REQUIRED.value
    assert record.requires_confirmation_reason
    # 未确认前 decision_text 是 normalized（不得把高风险低置信度直接当用户意图执行）
    assert record.decision_text() == record.transcript_normalized
    record.confirm()
    assert record.confirmation_state == ConfirmationState.CONFIRMED.value


def test_high_confidence_or_low_risk_no_confirmation():
    record = VoiceInputRecord.create(b"\x00\x01", "VI-4")
    record.apply_result(TranscriptResult(text="查询天气", confidence=0.93,
                                         language="zh", provider="mock", channel="local"))
    assert evaluate_confirmation(record, risk_level="high") == \
        ConfirmationState.NOT_REQUIRED.value
    record.apply_result(TranscriptResult(text="查询天气", confidence=0.3,
                                         language="zh", provider="mock", channel="local"))
    assert evaluate_confirmation(record, risk_level="low") == \
        ConfirmationState.NOT_REQUIRED.value


def test_rejected_confirmation_blocks_decision_text():
    record = VoiceInputRecord.create(b"\x00\x01", "VI-5")
    record.apply_result(TranscriptResult(text="转账给陌生人", confidence=0.35,
                                         language="zh", provider="mock", channel="local"))
    evaluate_confirmation(record, risk_level="high")
    record.reject()
    assert record.confirmation_state == ConfirmationState.REJECTED.value
    assert record.transcript_confirmed == ""


# ---------- 3 中英混合与日语路由 ----------

def test_language_detection_mixed_and_japanese():
    assert detect_language("你好世界") == "zh"
    assert detect_language("hello world") == "en"
    assert detect_language("你好 world 混合") == "zh-en"
    assert detect_language("こんにちは世界") == "ja"  # 假名优先判日语
    assert detect_language("") == "unknown"
    assert detect_language("123 456") == "unknown"


def test_router_local_first_cloud_on_quality_signals():
    local = ChannelConfig(name="local-faster-whisper", kind="local",
                          provider=MockSpeechProvider("x"),
                          languages=("zh", "ja", "en", "zh-en"))
    cloud = ChannelConfig(name="cloud-gateway", kind="cloud",
                          provider=MockSpeechProvider("x"),
                          languages=("zh", "ja", "en", "zh-en"),
                          supports_fuzzy=True, supports_proper_nouns=True,
                          supports_mixed=True)
    router = VoiceRouter([local, cloud])

    # 基础语言：本地优先（低延迟/隐私）
    d = router.route("zh-en")
    assert d.channel is local and not d.fallback_used

    # 质量信号本地不满足：升云端且标记 fallback
    d = router.route("zh-en", mixed=True)
    assert d.channel is cloud and d.fallback_used

    # 日语同样可路由到本地
    d = router.route("ja")
    assert d.channel is local

    # 语言本地不支持且无云端：明确降级（不静默）
    router2 = VoiceRouter([local])
    d = router2.route("fr")
    assert d.channel is local and d.fallback_used

    # 无任何通道：返回 None + 原因
    router3 = VoiceRouter([])
    d = router3.route("zh")
    assert d.channel is None and "无可用语音通道" in d.reason


def test_pipeline_streaming_partial_final_order():
    """流式：partial 多次、final 一次，final 最后到。"""
    pipeline = VoicePipeline(streaming_provider=MockStreamingProvider())
    records = list(pipeline.stream(b"\x00\x01", "VI-6", language="zh"))
    finals = [r for r in records if r.transcript_raw == "今天开会讨论预算"]
    assert len(records) == 3 and len(finals) == 1
    assert records[-1].transcript_raw == "今天开会讨论预算"
    assert [r.input_id for r in records] == ["VI-6-partial", "VI-6-partial",
                                             "VI-6-final"]


# ---------- 4 VAD / 降级 / provider 接入 ----------

def test_energy_vad_segments_and_silence():
    # 1.0s 静音 + 1.0s 语音 + 1.0s 静音
    speech = [30000 if i % 2 == 0 else -30000 for i in range(16000)]
    audio = _pcm([0] * 16000 + speech + [0] * 16000)
    segments = energy_vad(audio)
    assert len(segments) == 1
    assert 0.9 <= segments[0].start <= 1.2 and segments[0].end > segments[0].start
    # 纯静音：无段
    assert energy_vad(_pcm([0] * 16000)) == []
    # 非 PCM 短输入：不崩溃，空段
    assert energy_vad(b"\x00") == []


def test_pipeline_without_provider_degrades_explicitly():
    pipeline = VoicePipeline()
    record = pipeline.transcribe(b"\x00\x01", "VI-7")
    assert record.transcript_raw == ""
    assert any("无可用语音通道" in r for r in record.correction_reasons)


def test_gateway_voice_provider_parses_mock(mock_gateway):
    provider = GatewayVoiceProvider(mock_gateway)
    result = provider.transcribe(b"\x00\x01", language="zh")
    assert result.channel == "cloud"
    assert "预算一万二" in result.text and "场地费另算" in result.text
    assert result.language == "zh"
    assert result.confidence > 0.8
    assert len(result.segments) == 2
    assert result.segments[0]["start"] == 0.0


def test_gateway_voice_provider_unavailable_degrades():
    class DeadGateway:
        def speech_to_text(self, **kwargs):
            from senta.core.errors import ModelUnavailableError
            raise ModelUnavailableError("所有语音适配器均失败")

    provider = GatewayVoiceProvider(DeadGateway())
    result = provider.transcribe(b"\x00\x01", language="zh")
    assert result.text == "" and result.confidence == 0.0
    assert any("degrade_reason" in seg for seg in result.segments)


def test_whisper_voice_provider_converts_analysis():
    class StubAdapter:
        """假本地引擎：不走 faster-whisper，验证协议转换。"""

        def analyze_detailed(self, raw: bytes, mime_type: str = "") -> SpeechAnalysis:
            return SpeechAnalysis(
                segments=[
                    SpeechSegment(start=0.0, end=1.5, text="你好", confidence=0.9),
                    SpeechSegment(start=1.6, end=3.0, text="世界", confidence=0.8),
                ],
                text="你好世界",
                meta={"language": "zh", "degraded": False},
            )

    provider = WhisperVoiceProvider(adapter=StubAdapter())  # type: ignore[arg-type]
    result = provider.transcribe(b"\x00\x01", language="zh")
    assert result.text == "你好世界"
    assert result.channel == "local" and result.provider == "faster-whisper"
    assert result.language == "zh"
    assert result.confidence == pytest.approx(0.85, abs=0.001)
    assert result.segments[1]["text"] == "世界"


def test_whisper_voice_provider_degraded_marks_reason():
    class DegradedAdapter:
        def analyze_detailed(self, raw: bytes, mime_type: str = "") -> SpeechAnalysis:
            return SpeechAnalysis(segments=[], text="",
                                  meta={"degraded": True,
                                        "degrade_reason": "faster-whisper 引擎不可用"})

    provider = WhisperVoiceProvider(adapter=DegradedAdapter())  # type: ignore[arg-type]
    result = provider.transcribe(b"\x00\x01", language="zh")
    assert result.text == "" and result.confidence == 0.0
    assert result.segments[0]["degrade_reason"]


def test_voice_pipeline_wired_in_app():
    """应用装配：本地通道默认注册，云端通道按配置开关（协议预留）。"""
    from senta.api.app import create_app
    from senta.core.config import load_config
    from fastapi.testclient import TestClient

    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    app = create_app(config)
    with TestClient(app):
        router = app.state.voice_router
        pipeline = app.state.voice_pipeline
        decision = router.route("zh")
        assert decision.channel is not None and decision.channel.kind == "local"
        assert pipeline.provider is not None
