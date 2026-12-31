"""证据对象：来源绑定、区域定位、支持度、冲突检测与去重。

图片不只是 OCR：版面、表格、区域、关系和视觉对象都保留在 regions 中。
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from senta.core.hashing import content_hash
from senta.domain.base import SdaEntity


class EvidenceKind(str, Enum):
    TEXT = "text"
    PDF = "pdf"
    WORD = "word"
    CSV = "csv"
    IMAGE = "image"
    SCREENSHOT = "screenshot"
    SCAN = "scan"
    TABLE = "table"
    CHART = "chart"
    FLOWCHART = "flowchart"
    AUDIO = "audio"
    TRANSCRIPT = "transcript"
    EXTERNAL = "external"


class EvidenceStatus(str, Enum):
    INGESTED = "ingested"
    EXTRACTED = "extracted"
    CONFLICT = "conflict"
    CONFIRMED = "confirmed"
    REJECTED = "rejected"


class EvidenceRegion(BaseModel):
    """版面/表格/图表/视觉对象的区域定位。

    bbox 为 [x, y, w, h]，归一化到 0-1（页面/图片坐标系）。
    """

    region_id: str
    kind: str  # text_block | table | chart | shape | image | handwriting
    bbox: list[float] = Field(default_factory=lambda: [0.0, 0.0, 1.0, 1.0])
    page: int | None = None
    text: str | None = None
    # 表格：rows -> cells；图表：series/labels；关系：edges
    table: list[list[str]] | None = None
    relations: list[dict] = Field(default_factory=list)
    confidence: float = 1.0
    source: str = ""
    # F08.4：看不清就如实标记，不猜。区域内任何不可辨认内容都必须落在这里，
    # 上层据此提示"这段没看清"，而不是用低置信度文本冒充已识别。
    uncertain: bool = False
    uncertainty_reason: str = ""   # 模糊 | 遮挡 | 截断 | 手写难辨 | 分辨率低 | 语种不支持


class EvidenceObject(SdaEntity):
    evidence_id: str
    project_id: str
    kind: EvidenceKind
    title: str = ""
    status: EvidenceStatus = EvidenceStatus.INGESTED
    # 原文对象存储键（绝不因摘要删除）
    raw_ref: str
    content_sha256: str = ""
    mime_type: str = ""
    size_bytes: int = 0
    regions: list[EvidenceRegion] = Field(default_factory=list)
    extracted_text: str = ""
    # 提取结果 -> 事实/偏好等（由 ingest 管线填入）
    extracted_facts: list[str] = Field(default_factory=list)
    # 提取元信息：OCR 引擎/语言/降级原因/表格图表计数等（SDA-EVID-002）
    extraction_meta: dict = Field(default_factory=dict)
    # 冲突：与其他 evidence internal_id 的矛盾说明
    conflicts: list[dict] = Field(default_factory=list)
    support_score: float = 1.0
    classification: str | None = None  # 进入决策上下文前的分类
    user_confirmed: bool = False
    dedup_group: str | None = None  # 相同内容哈希归组

    def uncertain_regions(self) -> list[dict]:
        """F08.4：列出全部未看清区域；空列表表示没有识别不确定的内容。"""
        return [
            {"region_id": r.region_id, "reason": r.uncertainty_reason or "未说明",
             "page": r.page, "bbox": list(r.bbox)}
            for r in self.regions if r.uncertain
        ]

    def certainty_summary(self) -> dict:
        """给用户看的确定度摘要：看清了几块、哪块没看清、是否需要人确认。"""
        total = len(self.regions)
        uncertain = self.uncertain_regions()
        return {
            "regions_total": total,
            "regions_uncertain": len(uncertain),
            "uncertain": uncertain,
            "needs_user_confirmation": bool(uncertain) and not self.user_confirmed,
            "note": "未看清区域不作为事实依据；需要用户补拍、放大或直接说明。",
        }

    @classmethod
    def from_bytes(
        cls,
        project_id: str,
        evidence_id: str,
        kind: EvidenceKind,
        raw: bytes,
        raw_ref: str,
        title: str = "",
        mime_type: str = "",
    ) -> "EvidenceObject":
        return cls(
            evidence_id=evidence_id,
            project_id=project_id,
            kind=kind,
            raw_ref=raw_ref,
            title=title,
            mime_type=mime_type,
            size_bytes=len(raw),
            content_sha256=content_hash(raw),
        )
