"""证据侧结构化输出 Schema（SDA-EVID-002/003）：视觉分析与语音转写。

与 conversation.schemas 同构：模型输出必须过 pydantic 校验，不过则重试/降级。
视觉模型只输出版面语义（区域/表格/图表/关系），坐标一律归一化 0-1；
语音模型只输出转写语义（时间段/文本/说话人/词级时间），时间一律秒。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class VisionRegionSpec(BaseModel):
    """视觉模型输出的单个区域。bbox = [x, y, w, h] 归一化 0-1。"""

    region_id: str = ""
    kind: str = "text_block"  # text_block | table | chart | flowchart | shape | image | handwriting
    bbox: list[float] = Field(default_factory=lambda: [0.0, 0.0, 1.0, 1.0])
    text: str | None = None
    table: list[list[str]] | None = None
    relations: list[dict] = Field(default_factory=list)
    confidence: float = 0.5


class VisionAnalysisResult(BaseModel):
    """视觉模型的结构化分析结果：regions 必填（可为空列表表示无内容）。"""

    regions: list[VisionRegionSpec] = Field(default_factory=list)


class SpeechWordSpec(BaseModel):
    """词级时间戳（秒）。引擎不支持时省略。"""

    start: float = 0.0
    end: float = 0.0
    word: str = ""


class SpeechSegmentSpec(BaseModel):
    """语音模型输出的单个转写段。时间单位秒；speaker 引擎不支持时为空。"""

    start: float = 0.0
    end: float = 0.0
    text: str = ""
    speaker: str | None = None
    confidence: float = 0.5
    words: list[SpeechWordSpec] = Field(default_factory=list)


class SpeechAnalysisResult(BaseModel):
    """语音模型的结构化转写结果：segments 必填（可为空列表表示无语音内容）。"""

    segments: list[SpeechSegmentSpec] = Field(default_factory=list)
    language: str = ""
