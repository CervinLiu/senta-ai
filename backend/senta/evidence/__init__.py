"""证据包：文档适配、视觉适配（OCR 结构化）、语音适配（转写结构化）、摄取管线。"""

from senta.evidence.document import detect_kind, extract_text
from senta.evidence.ingest import EvidenceIngestor
from senta.evidence.ocr import OcrEngine
from senta.evidence.speech import (
    GatewaySpeechAdapter,
    SpeechAdapter,
    SpeechAnalysis,
    SpeechAnalyzer,
    SpeechSegment,
    WhisperEngine,
    WhisperSpeechAdapter,
    default_speech_analyzer,
    transcript_region,
)
from senta.evidence.vision import (
    GatewayVisionAdapter,
    LocalVisionAdapter,
    TesseractVisionAdapter,
    VisionAdapter,
    VisionAnalysis,
    VisionAnalyzer,
    default_vision_analyzer,
)

__all__ = [
    "detect_kind", "extract_text", "EvidenceIngestor",
    "VisionAdapter", "LocalVisionAdapter", "GatewayVisionAdapter",
    "TesseractVisionAdapter", "VisionAnalyzer", "VisionAnalysis",
    "default_vision_analyzer", "OcrEngine",
    "SpeechAdapter", "WhisperSpeechAdapter", "GatewaySpeechAdapter",
    "SpeechAnalyzer", "SpeechAnalysis", "SpeechSegment", "WhisperEngine",
    "default_speech_analyzer", "transcript_region",
]
