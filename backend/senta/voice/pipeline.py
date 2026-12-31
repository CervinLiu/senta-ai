"""语音输入管线（1.0.17，SDA-VOICE-001）：协议层 + 三态转写 + 确认门。

    不把语音简化为一次性 speech_to_text()：
    AudioCapture → VAD → Denoise → StreamingASR → Punctuation
    → LanguageDetection → ContextCorrection → IntentParser → TaskClassifier → SDA

协议层不写死任何供应商：SpeechProvider / StreamingSpeechProvider / VoiceRouter
三个协议，豆包、腾讯云、阿里云、Gemini Live/Transcribe、本地 faster-whisper
都按配置接入（本轮只联调本地 faster-whisper 通道；云端通道为协议预留，
测试用 MockProvider，报告不得写成"豆包级原生语音已完成"）。

三态转写（不可互相覆盖）：
    transcript_raw         模型原始输出，一字不改
    transcript_normalized  规范化（标点/数字/专名规则），记录纠正原因
    transcript_confirmed   用户确认后的版本；低置信度 + 高风险必须确认
系统不得把 normalized 伪装成用户原话——两者分离存储、分别可查。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable, Iterator, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from senta.core.hashing import stable_hash


# ---------- 协议层 ----------


@runtime_checkable
class SpeechProvider(Protocol):
    """批量转写协议（本地/云端通道同一接口）。"""

    name: str
    channel: str  # "local" | "cloud"

    def transcribe(self, audio: bytes, language: str = "") -> "TranscriptResult": ...


@runtime_checkable
class StreamingSpeechProvider(Protocol):
    """流式转写协议：partial 可多次，final 一次。"""

    name: str
    channel: str

    def stream_transcribe(self, audio: bytes, language: str = "") -> Iterator["TranscriptResult"]: ...


@dataclass
class TranscriptResult:
    """一次转写结果（raw 语义：provider 说什么就是什么）。"""

    text: str
    language: str = ""
    confidence: float = 0.0
    is_final: bool = True
    segments: list[dict] = field(default_factory=list)
    provider: str = ""
    channel: str = ""


# ---------- 语言检测 ----------

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_LATIN_RE = re.compile(r"[A-Za-z]")


def detect_language(text: str) -> str:
    """脚本级语言检测：中文普通话 / 日语 / 英语 / 中英混合。

    返回语言码：zh | ja | en | zh-en（中英混合）| unknown。
    规则 deliberately 简单可解释——检测结果只用于路由与记录，
    不作为任何安全判定依据。
    """
    if not text or not text.strip():
        return "unknown"
    cjk = len(_CJK_RE.findall(text))
    kana = len(_KANA_RE.findall(text))
    latin = len(_LATIN_RE.findall(text))
    if kana:
        return "ja"
    if cjk and latin:
        return "zh-en"
    if cjk:
        return "zh"
    if latin:
        return "en"
    return "unknown"


# ---------- VAD / 规范化 ----------


@dataclass
class VadSegment:
    start: float
    end: float
    energy: float


def energy_vad(audio: bytes, sample_rate: int = 16000, frame_ms: int = 20,
               threshold_ratio: float = 0.15) -> list[VadSegment]:
    """能量 VAD（离线、无模型依赖）：按帧 RMS 切出语音段。

    PCM16 单声道假设；非 PCM 输入返回空列表（由上层记录降级原因）。
    小声语音靠相对阈值（整体能量的比例）而非绝对阈值捕捉。
    """
    if len(audio) < 2:
        return []
    import array

    samples = array.array("h")
    samples.frombytes(audio[: len(audio) // 2 * 2])
    if sys_byteorder_big():
        samples.byteswap()
    if not samples:
        return []
    frame = max(1, int(sample_rate * frame_ms / 1000))
    rms_values: list[float] = []
    for i in range(0, len(samples), frame):
        chunk = samples[i:i + frame]
        if not chunk:
            break
        rms = (sum(s * s for s in chunk) / len(chunk)) ** 0.5
        rms_values.append(rms)
    if not rms_values:
        return []
    peak = max(rms_values) or 1.0
    threshold = peak * threshold_ratio
    segments: list[VadSegment] = []
    start = None
    for idx, rms in enumerate(rms_values):
        if rms >= threshold and start is None:
            start = idx
        elif rms < threshold and start is not None:
            segments.append(VadSegment(start * frame_ms / 1000.0,
                                       idx * frame_ms / 1000.0, peak))
            start = None
    if start is not None:
        segments.append(VadSegment(start * frame_ms / 1000.0,
                                   len(rms_values) * frame_ms / 1000.0, peak))
    return segments


def sys_byteorder_big() -> bool:
    import sys

    return sys.byteorder == "big"


# 口语 → 书面规范化规则（可解释、离线；规则表按需扩充）
_PUNCT_RULES: tuple[tuple[str, str], ...] = (
    (r"\s+", " "),
    (r"\s*([，。！？；：])\s*", r"\1"),
)
_NUM_WORDS = {"零": "0", "一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
              "六": "6", "七": "7", "八": "8", "九": "9", "十": "10"}


def normalize_transcript(raw: str) -> tuple[str, list[str]]:
    """规范化转写：空白/标点归一 + 中文数字词替换。返回 (文本, 纠正原因列表)。

    规范化结果绝不回写 raw——调用方拿到的两个字符串相互独立。
    """
    reasons: list[str] = []
    text = raw
    for pattern, repl in _PUNCT_RULES:
        new = re.sub(pattern, repl, text)
        if new != text:
            reasons.append(f"标点/空白规范化: {pattern}")
        text = new
    for word, digit in _NUM_WORDS.items():
        if word in text:
            text = text.replace(word, digit)
            reasons.append(f"中文数字替换: {word}→{digit}")
    text = text.strip()
    return text, reasons


# ---------- 语音输入记录（三态 + 元数据） ----------


class ConfirmationState(str, Enum):
    NOT_REQUIRED = "not_required"
    REQUIRED = "required"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class VoiceInputRecord(BaseModel):
    """一条语音输入的全量记录。三态分离，元数据齐备。"""

    model_config = ConfigDict(use_enum_values=True)

    input_id: str
    audio_sha256: str
    audio_bytes: int = 0
    language: str = "unknown"
    segments: list[dict] = Field(default_factory=list)
    transcript_raw: str = ""
    transcript_normalized: str = ""
    transcript_confirmed: str = ""
    confidence: float = 0.0
    correction_reasons: list[str] = Field(default_factory=list)
    confirmation_state: str = ConfirmationState.NOT_REQUIRED.value
    engine_category: str = ""       # local_faster_whisper | cloud_<provider> | mock
    provider: str = ""
    channel: str = ""
    requires_confirmation_reason: str = ""

    @classmethod
    def create(cls, audio: bytes, input_id: str) -> "VoiceInputRecord":
        return cls(
            input_id=input_id,
            audio_sha256=hashlib.sha256(audio).hexdigest(),
            audio_bytes=len(audio),
        )

    def apply_result(self, result: TranscriptResult) -> None:
        """填入原始转写并派生规范化版本（分离存储）。"""
        self.transcript_raw = result.text
        normalized, reasons = normalize_transcript(result.text)
        self.transcript_normalized = normalized
        self.correction_reasons = reasons
        self.confidence = result.confidence
        self.language = result.language or detect_language(result.text)
        self.segments = list(result.segments)
        self.provider = result.provider
        self.channel = result.channel

    def decision_text(self) -> str:
        """进入决策/外部执行的文本：confirmed 优先，否则 normalized。

        raw 与 normalized 分离的意义就在于这里——确认前用 normalized，
        确认后用 confirmed，两者都可审计，谁也不是谁的伪装。
        """
        return self.transcript_confirmed or self.transcript_normalized

    def confirm(self, text: str = "") -> None:
        self.transcript_confirmed = text or self.transcript_normalized
        self.confirmation_state = ConfirmationState.CONFIRMED.value

    def reject(self) -> None:
        self.confirmation_state = ConfirmationState.REJECTED.value


# ---------- 确认门 ----------

# 置信度低于该值且风险等级为 high 时，必须人工确认
LOW_CONFIDENCE_THRESHOLD = 0.6


def evaluate_confirmation(record: VoiceInputRecord, risk_level: str = "low") -> str:
    """低置信度 + 高风险 → 必须确认；其余按需。

    判据刻意简单可查：confidence < 0.6 且 risk==high → required。
    """
    if record.confidence < LOW_CONFIDENCE_THRESHOLD and risk_level == "high":
        record.confirmation_state = ConfirmationState.REQUIRED.value
        record.requires_confirmation_reason = (
            f"低置信度({record.confidence:.2f} < {LOW_CONFIDENCE_THRESHOLD})"
            f"叠加高风险({risk_level})：必须人工确认后才可进入决策或外部执行"
        )
        return record.confirmation_state
    record.confirmation_state = ConfirmationState.NOT_REQUIRED.value
    record.requires_confirmation_reason = ""
    return record.confirmation_state


# ---------- 管线 ----------


class PipelineStage(Protocol):
    name: str

    def run(self, audio: bytes, record: VoiceInputRecord) -> VoiceInputRecord: ...


class LanguageDetectionStage:
    name = "language_detection"

    def run(self, audio: bytes, record: VoiceInputRecord) -> VoiceInputRecord:
        if not record.language or record.language == "unknown":
            record.language = detect_language(record.transcript_raw)
        return record


class ContextCorrectionStage:
    """上下文纠偏：按项目上下文修专名（规则版；模型版走 VoiceRouter 云端通道）。"""

    name = "context_correction"

    def __init__(self, proper_nouns: dict[str, str] | None = None) -> None:
        self._proper_nouns = proper_nouns or {}

    def run(self, audio: bytes, record: VoiceInputRecord) -> VoiceInputRecord:
        if not self._proper_nouns:
            return record
        text = record.transcript_normalized
        for wrong, right in self._proper_nouns.items():
            if wrong in text:
                text = text.replace(wrong, right)
                record.correction_reasons.append(f"专名纠正: {wrong}→{right}")
        record.transcript_normalized = text
        return record


class IntentParserStage:
    """意图切分（规则版）：按句读切意图候选，喂给 TaskClassifier。"""

    name = "intent_parser"

    def run(self, audio: bytes, record: VoiceInputRecord) -> VoiceInputRecord:
        intents = [s.strip() for s in re.split(r"[。！？!?；;]", record.transcript_normalized)
                   if s.strip()]
        record.segments = record.segments or []
        if intents and isinstance(record.segments, list):
            # 意图只进段落的 intent 字段，不改三态文本
            for seg in record.segments:
                if isinstance(seg, dict) and "intent" not in seg:
                    seg["intent"] = intents[0] if len(intents) == 1 else ""
        return record


@dataclass
class VoicePipeline:
    """语音输入管线：阶段链 + 路由 + 记录。"""

    provider: SpeechProvider | None = None
    streaming_provider: StreamingSpeechProvider | None = None
    stages: list = field(default_factory=lambda: [
        LanguageDetectionStage(), ContextCorrectionStage(), IntentParserStage(),
    ])

    def transcribe(self, audio: bytes, input_id: str, language: str = "") -> VoiceInputRecord:
        record = VoiceInputRecord.create(audio, input_id)
        if self.provider is None:
            record.transcript_raw = ""
            record.correction_reasons.append("无可用语音通道：降级为空转写（需真实供应商验证）")
            return record
        result = self.provider.transcribe(audio, language=language)
        record.apply_result(result)
        record.engine_category = f"{result.channel}_{self.provider.name}"
        for stage in self.stages:
            record = stage.run(audio, record)
        return record

    def stream(self, audio: bytes, input_id: str, language: str = "") -> Iterator[VoiceInputRecord]:
        """流式转写：每次 partial 产出一条记录副本，final 一条定稿。"""
        if self.streaming_provider is None:
            yield self.transcribe(audio, input_id, language)
            return
        for result in self.streaming_provider.stream_transcribe(audio, language=language):
            record = VoiceInputRecord.create(audio, f"{input_id}-{'final' if result.is_final else 'partial'}")
            record.apply_result(result)
            record.engine_category = f"{result.channel}_{self.streaming_provider.name}"
            for stage in self.stages:
                record = stage.run(audio, record)
            yield record
