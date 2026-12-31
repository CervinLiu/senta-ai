"""语音包对外出口（1.0.17，SDA-VOICE-001）。"""

from senta.voice.pipeline import (
    LOW_CONFIDENCE_THRESHOLD,
    ConfirmationState,
    ContextCorrectionStage,
    IntentParserStage,
    LanguageDetectionStage,
    PipelineStage,
    SpeechProvider,
    StreamingSpeechProvider,
    TranscriptResult,
    VadSegment,
    VoiceInputRecord,
    VoicePipeline,
    detect_language,
    energy_vad,
    evaluate_confirmation,
    normalize_transcript,
)
from senta.voice.providers import GatewayVoiceProvider, WhisperVoiceProvider
from senta.voice.router import ChannelConfig, RouteDecision, VoiceRouter

__all__ = [
    "LOW_CONFIDENCE_THRESHOLD",
    "ConfirmationState",
    "ContextCorrectionStage",
    "IntentParserStage",
    "LanguageDetectionStage",
    "PipelineStage",
    "SpeechProvider",
    "StreamingSpeechProvider",
    "TranscriptResult",
    "VadSegment",
    "VoiceInputRecord",
    "VoicePipeline",
    "ChannelConfig",
    "RouteDecision",
    "VoiceRouter",
    "GatewayVoiceProvider",
    "WhisperVoiceProvider",
    "detect_language",
    "energy_vad",
    "evaluate_confirmation",
    "normalize_transcript",
]
