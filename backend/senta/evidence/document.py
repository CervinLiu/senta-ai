"""DocumentAdapter：文本/Markdown/CSV/JSON/PDF/Word 基础输入管线（SDA-EVID-001）。

PDF 用 pypdf（可选依赖，缺失时明确报错而不是静默失败）；
Word 用 python-docx（可选）；CSV/JSON/文本用标准库。
提取结果保留结构与来源，不删除原文。
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field

from senta.core.errors import ValidationError
from senta.domain.evidence import EvidenceKind, EvidenceRegion


@dataclass
class ExtractionOutput:
    text: str = ""
    regions: list[EvidenceRegion] = field(default_factory=list)
    tables: list[list[list[str]]] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


def extract_text(raw: bytes, kind: str) -> ExtractionOutput:
    kind = kind.lower()
    if kind in ("text", "markdown", "md", "txt"):
        return _extract_plain(raw)
    if kind == "csv":
        return _extract_csv(raw)
    if kind == "json":
        return _extract_json(raw)
    if kind == "pdf":
        return _extract_pdf(raw)
    if kind in ("word", "docx"):
        return _extract_docx(raw)
    raise ValidationError(f"不支持的文档类型: {kind}（支持 text/markdown/csv/json/pdf/word）")


def _extract_plain(raw: bytes) -> ExtractionOutput:
    text = raw.decode("utf-8", errors="replace")
    regions = []
    offset = 0
    for index, paragraph in enumerate(text.split("\n\n")):
        if not paragraph.strip():
            continue
        y = min(1.0, offset / max(1, len(text)))
        regions.append(
            EvidenceRegion(
                region_id=f"p{index}",
                kind="text_block",
                bbox=[0.0, y, 1.0, min(1.0, y + 0.1)],
                text=paragraph.strip()[:2000],
                confidence=1.0,
            )
        )
        offset += len(paragraph) + 2
    return ExtractionOutput(text=text, regions=regions, meta={"chars": len(text)})


def _extract_csv(raw: bytes) -> ExtractionOutput:
    text = raw.decode("utf-8-sig", errors="replace")
    reader = csv.reader(io.StringIO(text))
    rows = [row for row in reader if row]
    table = rows[:200]
    region = EvidenceRegion(
        region_id="table-1", kind="table", bbox=[0.0, 0.0, 1.0, 1.0],
        table=table, confidence=1.0,
    )
    flat = "\n".join(",".join(row) for row in rows[:500])
    meta: dict = {"rows": len(rows)}
    if len(rows) > 200 or len(rows) > 500:
        # 截断必须如实说：不能一边只读前 500 行，一边标 degraded=false 说读全了
        meta.update(
            degraded=True,
            truncated=True,
            read_rows=min(len(rows), 500),
            table_rows=min(len(rows), 200),
            degrade_reason=f"CSV 共 {len(rows)} 行，仅前 500 行参与文本检索、前 200 行进入表格；其余未读",
            unread_scope=f"第 {min(len(rows), 500) + 1} 行至第 {len(rows)} 行",
        )
    return ExtractionOutput(text=flat, regions=[region], tables=[table], meta=meta)


def _extract_json(raw: bytes) -> ExtractionOutput:
    text = raw.decode("utf-8", errors="replace")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValidationError(f"JSON 解析失败: {exc}") from exc
    return ExtractionOutput(text=json.dumps(data, ensure_ascii=False, indent=2), meta={"type": type(data).__name__})


def _extract_pdf(raw: bytes) -> ExtractionOutput:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise ValidationError("PDF 支持需要安装 pypdf（pip install pypdf）") from exc
    reader = PdfReader(io.BytesIO(raw))
    regions: list[EvidenceRegion] = []
    texts: list[str] = []
    for page_no, page in enumerate(reader.pages[:100]):
        page_text = page.extract_text() or ""
        texts.append(f"[第{page_no + 1}页]\n{page_text}")
        if page_text.strip():
            regions.append(
                EvidenceRegion(
                    region_id=f"page-{page_no + 1}",
                    kind="text_block",
                    bbox=[0.0, 0.0, 1.0, 1.0],
                    page=page_no + 1,
                    text=page_text[:4000],
                    confidence=0.9,
                )
            )
    meta: dict = {"pages": len(reader.pages)}
    if len(reader.pages) > 100:
        meta.update(
            degraded=True,
            truncated=True,
            read_pages=100,
            degrade_reason=f"PDF 共 {len(reader.pages)} 页，仅前 100 页参与判断；其余未读",
            unread_scope=f"第 101 页至第 {len(reader.pages)} 页",
        )
    return ExtractionOutput(text="\n".join(texts), regions=regions, meta=meta)


def _extract_docx(raw: bytes) -> ExtractionOutput:
    try:
        import docx
    except ImportError as exc:
        raise ValidationError("Word 支持需要安装 python-docx（pip install python-docx）") from exc
    document = docx.Document(io.BytesIO(raw))
    texts: list[str] = []
    regions: list[EvidenceRegion] = []
    for index, paragraph in enumerate(document.paragraphs):
        if paragraph.text.strip():
            texts.append(paragraph.text)
            regions.append(
                EvidenceRegion(
                    region_id=f"para-{index}", kind="text_block",
                    bbox=[0.0, 0.0, 1.0, 1.0], text=paragraph.text[:2000], confidence=1.0,
                )
            )
    for t_index, table in enumerate(document.tables):
        rows = [[cell.text for cell in row.cells] for row in table.rows]
        regions.append(
            EvidenceRegion(
                region_id=f"table-{t_index}", kind="table",
                bbox=[0.0, 0.0, 1.0, 1.0], table=rows[:100], confidence=1.0,
            )
        )
        texts.extend(",".join(row) for row in rows)
    return ExtractionOutput(text="\n".join(texts), regions=regions,
                            tables=[[r.table for r in regions if r.kind == "table"]][0] if regions else [],
                            meta={"paragraphs": len(document.paragraphs), "tables": len(document.tables)})


def detect_kind(filename: str, mime_type: str = "") -> str:
    name = filename.lower()
    if name.endswith(".pdf"):
        return "pdf"
    if name.endswith(".docx"):
        return "word"
    if name.endswith(".csv"):
        return "csv"
    if name.endswith(".json"):
        return "json"
    if name.endswith((".md", ".markdown")):
        return "markdown"
    if name.endswith((".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")):
        return "image"
    if name.endswith((".mp3", ".wav", ".m4a", ".ogg")):
        return "audio"
    if name.endswith(".txt"):
        return "text"
    return "text"
