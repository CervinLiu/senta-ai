"""视觉结构化测试（SDA-EVID-002）：OCR 引擎、版面、表格、图表、流程图、视觉关系。

覆盖清单：
 1 OCR 引擎探测与 TSV 解析   2 引擎缺失显式报错   3 词级坐标 → 行级文本块
 4 框线网格 → 表格结构化     5 柱状图 → 图表 + 柱条关系   6 流程图 → 形状 + 连接关系
 7 题注关系                  8 引擎故障降级不静默   9 网关视觉结构化与降级
10 Mock 视觉结构化          11 混合分析器合并去重  12 图片摄取入库（OCR）
13 摄取降级路径              14 SQLite 隔离（F-09 回归）  15 API 上传图片证据
"""

from __future__ import annotations

import io

import pytest

from senta.core.errors import ModelUnavailableError, ValidationError
from senta.evidence import (
    EvidenceIngestor,
    LocalVisionAdapter,
    OcrEngine,
    TesseractVisionAdapter,
    VisionAnalyzer,
    default_vision_analyzer,
)
from senta.evidence.vision import GatewayVisionAdapter, _bar_columns, _ink_components
from senta.kernel import SdaKernel
from senta.models.mock import MockAdapter

# ---------- 夹具 ----------


@pytest.fixture()
def kernel() -> SdaKernel:
    return SdaKernel(config={"storage": {"backend": "memory"}})


@pytest.fixture()
def project(kernel):
    return kernel.create_project("视觉测试项目", "SDA-EVID-002")


def _has_pillow() -> bool:
    try:
        import PIL  # noqa: F401
    except ImportError:
        return False
    return True


def _has_tesseract() -> bool:
    return OcrEngine().available()


def _font(size: int = 24):
    from PIL import ImageFont

    for path in (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _draw(render) -> bytes:
    """render(draw, font) → PNG 字节。PIL 缺失时测试跳过。"""
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    from PIL import Image

    image = Image.new("RGB", (640, 480), "white")
    render(image, _font())
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def _text_image() -> bytes:
    def render(image, font):
        from PIL import ImageDraw

        draw = ImageDraw.Draw(image)
        draw.text((20, 16), "VENUE QUOTE 2026", fill="black", font=font)
        draw.text((20, 60), "Item A costs 800 yuan", fill="black", font=font)
        draw.text((20, 104), "Item B costs 1200 yuan", fill="black", font=font)

    return _draw(render)


def _table_image() -> bytes:
    def render(image, font):
        from PIL import ImageDraw

        draw = ImageDraw.Draw(image)
        draw.rectangle([20, 110, 620, 210], outline="black", width=2)
        draw.line([(20, 160), (620, 160)], fill="black", width=2)
        draw.line([(320, 110), (320, 210)], fill="black", width=2)
        draw.text((35, 122), "name", fill="black", font=font)
        draw.text((335, 122), "price", fill="black", font=font)
        draw.text((35, 172), "venue", fill="black", font=font)
        draw.text((335, 172), "800", fill="black", font=font)

    return _draw(render)


def _chart_image() -> bytes:
    def render(image, font):
        from PIL import ImageDraw

        draw = ImageDraw.Draw(image)
        draw.rectangle([60, 300, 110, 400], fill="black")
        draw.rectangle([160, 330, 210, 400], fill="black")
        draw.rectangle([260, 360, 310, 400], fill="black")
        draw.line([(40, 400), (560, 400)], fill="black", width=2)
        draw.text((20, 240), "Budget", fill="black", font=font)
        draw.text((20, 420), "bar chart below title", fill="black", font=font)

    return _draw(render)


def _flowchart_image() -> bytes:
    def render(image, font):
        from PIL import ImageDraw

        draw = ImageDraw.Draw(image)
        draw.rectangle([60, 100, 160, 180], fill="black")
        draw.rectangle([420, 100, 520, 180], fill="black")
        draw.line([(160, 140), (420, 140)], fill="black", width=3)
        draw.text((80, 200), "start", fill="black", font=font)
        draw.text((440, 200), "end", fill="black", font=font)

    return _draw(render)


# ---------- 1 OCR 引擎 ----------

def test_ocr_engine_detects_languages():
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    engine = OcrEngine()
    assert engine.available() is True
    assert "eng" in engine.installed_languages()
    assert "eng" in engine.languages()
    assert engine.version()


def test_ocr_rows_have_word_boxes():
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    rows = OcrEngine().image_to_rows(_text_image())
    words = [r for r in rows if r["text"].strip()]
    assert words, "应识别出词"
    first = words[0]
    assert first["level"] == 5
    assert first["width"] > 0 and first["height"] > 0
    assert first["conf"] > 0


def test_ocr_engine_missing_raises(monkeypatch):
    engine = OcrEngine()
    monkeypatch.setattr(engine, "available", lambda: False)
    with pytest.raises(ValidationError, match="OCR 引擎不可用"):
        engine.image_to_rows(_text_image() if _has_pillow() else b"x", "image/png")


# ---------- 3 行级文本块 ----------

def test_ocr_text_blocks_line_level():
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    analysis = TesseractVisionAdapter().analyze_detailed(_text_image(), "image/png")
    assert analysis.meta["degraded"] is False
    blocks = [r for r in analysis.regions if r.kind == "text_block"]
    assert len(blocks) >= 3
    joined = "\n".join(r.text or "" for r in blocks)
    assert "VENUE" in joined and "QUOTE" in joined
    for block in blocks:
        assert all(0.0 <= v <= 1.0 for v in block.bbox)
        assert block.confidence > 0


# ---------- 4 表格 ----------

def test_ruled_grid_becomes_table():
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    analysis = TesseractVisionAdapter().analyze_detailed(_table_image(), "image/png")
    tables = [r for r in analysis.regions if r.kind == "table"]
    assert len(tables) == 1
    table = tables[0].table
    assert len(table) == 2 and len(table[0]) == 2
    flat = " ".join(" ".join(row) for row in table).lower()
    assert "name" in flat and "price" in flat and "venue" in flat and "800" in flat
    assert analysis.tables == [table]
    # 表格词不重复进文本块
    blocks = [r for r in analysis.regions if r.kind == "text_block"]
    assert all("venue" not in (b.text or "") for b in blocks)


# ---------- 5 图表 ----------

def test_bar_chart_detection_and_bar_relations():
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    analysis = TesseractVisionAdapter().analyze_detailed(_chart_image(), "image/png")
    charts = [r for r in analysis.regions if r.kind == "chart"]
    assert len(charts) == 1
    chart = charts[0]
    bars = [rel for rel in chart.relations if rel.get("type") == "bar"]
    assert len(bars) == 3
    ranks = sorted(rel["height_rank"] for rel in bars)
    assert ranks == [1, 2, 3]  # 最高柱排名 1
    assert analysis.meta["charts"] == 1


def test_bar_columns_helper_ignores_axis():
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    from PIL import Image

    image = Image.new("L", (100, 50), 255)
    image.putpixel((50, 10), 0)  # 轴线细列
    for x in range(10, 30):
        for y in range(20, 50):
            image.putpixel((x, y), 0)  # 一根高柱
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    pixel = _ink_components(buffer.getvalue())
    assert pixel is not None
    comps, grid_w, _grid_h, _pixels = pixel
    comp = max(comps, key=lambda c: c.area)
    runs = _bar_columns(_pixels, grid_w, comp)
    assert len(runs) == 1
    assert runs[0][2] == 1  # 唯一柱即最高


# ---------- 6 流程图 ----------

def test_flowchart_shapes_and_connectors():
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    analysis = TesseractVisionAdapter().analyze_detailed(_flowchart_image(), "image/png")
    shapes = [r for r in analysis.regions if r.kind == "shape"]
    flows = [r for r in analysis.regions if r.kind == "flowchart"]
    assert len(shapes) == 2 and len(flows) == 1
    connectors = [rel for rel in flows[0].relations if rel.get("type") == "connector"]
    assert len(connectors) == 1
    assert connectors[0]["from"] != connectors[0]["to"]
    assert connectors[0]["orientation"] == "h"
    assert analysis.meta["connectors"] == 1
    assert analysis.meta["charts"] == 0  # 不被误判为图表


# ---------- 7 题注关系 ----------

def test_caption_relation_below_chart():
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    analysis = TesseractVisionAdapter().analyze_detailed(_chart_image(), "image/png")
    captions = [
        rel for region in analysis.regions
        for rel in region.relations if rel.get("type") == "caption_of"
    ]
    assert captions, "图表下方文本应识别为题注"
    assert captions[0]["target"].startswith("chart")


# ---------- 8 降级不静默 ----------

def test_degrade_when_ocr_engine_unavailable(monkeypatch):
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    adapter = TesseractVisionAdapter(engine=OcrEngine())
    monkeypatch.setattr(adapter.engine, "available", lambda: False)
    analysis = adapter.analyze_detailed(_text_image(), "image/png")
    assert analysis.meta["degraded"] is True
    assert analysis.meta["engine"] == "none"
    assert "OCR" in analysis.meta["degrade_reason"]
    # 降级到本地版面：仍有区域（整页 + 内容带），不是空结果
    kinds = {r.kind for r in analysis.regions}
    assert "image" in kinds


def test_degrade_when_image_undecodable():
    adapter = TesseractVisionAdapter()
    analysis = adapter.analyze_detailed(b"not-an-image", "image/png")
    assert analysis.meta["degraded"] is True


# ---------- 9 网关视觉 ----------

class _FakeGateway:
    """脚本化网关：按图片数返回预置内容，模拟结构化/失败两种路径。"""

    def __init__(self, content: str, parsed=None):
        from senta.models.base import ModelResponse

        self._response = ModelResponse(
            content=content, parsed=parsed, model="fake-vision", adapter="fake"
        )

    def vision(self, messages, images, **kwargs):
        return self._response


def test_gateway_vision_structured_parse():
    import json

    payload = {
        "regions": [
            {"region_id": "g1", "kind": "table", "bbox": [0.1, 0.1, 0.8, 0.3],
             "table": [["a", "b"], ["1", "2"]]},
            {"region_id": "g2", "kind": "chart", "bbox": [0.1, 0.5, 0.8, 0.4],
             "relations": [{"type": "bar", "bbox": [0.2, 0.6, 0.1, 0.2], "height_rank": 1}]},
        ]
    }
    adapter = GatewayVisionAdapter(_FakeGateway(json.dumps(payload, ensure_ascii=False), payload))
    regions = adapter.analyze(_text_image() if _has_pillow() else b"x", "image/png")
    kinds = [r.kind for r in regions]
    assert kinds == ["table", "chart"]
    assert regions[0].table == [["a", "b"], ["1", "2"]]
    assert regions[1].relations[0]["type"] == "bar"
    assert all(r.source == "gateway-vision" for r in regions)


def test_gateway_vision_unavailable_degrades(monkeypatch):
    if not _has_pillow():
        pytest.skip("PIL 未安装")

    class _DeadGateway:
        def vision(self, messages, images, **kwargs):
            raise ModelUnavailableError("未配置视觉模型")

    analysis = GatewayVisionAdapter(_DeadGateway()).analyze_detailed(_text_image(), "image/png")
    assert analysis.meta["degraded"] is True
    assert analysis.meta["engine"] == "gateway"
    assert analysis.regions  # 降级到本地版面，非空


# ---------- 10 Mock 视觉 ----------

def test_mock_adapter_vision_structure():
    from senta.models.base import ModelRequest

    adapter = MockAdapter()
    response = adapter.vision(ModelRequest(messages=[], images=["data:image/png;base64,AA"]))
    kinds = {region["kind"] for region in response.parsed["regions"]}
    assert {"text_block", "table", "chart", "flowchart"} <= kinds
    table = next(r for r in response.parsed["regions"] if r["kind"] == "table")
    assert table["table"][0] == ["项目", "预算"]
    chart = next(r for r in response.parsed["regions"] if r["kind"] == "chart")
    assert any(rel["type"] == "bar" for rel in chart["relations"])


# ---------- 11 混合分析器 ----------

def test_vision_analyzer_merges_and_dedups():
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    import json

    # 模型返回与 OCR 表格高度重叠的区域（应被去重）与独有 flowchart（应并入）
    payload = {
        "regions": [
            {"region_id": "g-table", "kind": "table", "bbox": [0.05, 0.25, 0.9, 0.3],
             "table": [["x", "y"]]},
            {"region_id": "g-flow", "kind": "flowchart", "bbox": [0.6, 0.85, 0.35, 0.12],
             "relations": [{"type": "connector", "from": "a", "to": "b", "orientation": "h"}]},
        ]
    }
    gateway_stub = _FakeGateway(json.dumps(payload, ensure_ascii=False), payload)
    analyzer = VisionAnalyzer(gateway=gateway_stub)
    analysis = analyzer.analyze_detailed(_table_image(), "image/png")
    kinds = [r.kind for r in analysis.regions]
    assert analysis.meta["gateway"] is True
    assert analysis.meta["gateway_regions"] == 2
    assert analysis.meta["gateway_error"] == ""
    assert kinds.count("table") == 1  # 重叠表格被去重
    assert "flowchart" in kinds  # 模型独有区域并入


# ---------- 11b 跨类型区域合并（D-087，1.0.16 修复跨类型误删） ----------


class _BrokenOcrEngine:
    """强制 OCR 降级的引擎：复现无 tesseract 环境（审计实测失败场景，F-48）。"""

    def available(self) -> bool:
        return False

    def image_to_rows(self, raw, mime_type=""):
        raise ValidationError("tesseract 二进制不可用")


def _degraded_ocr_analyzer(payload: dict) -> VisionAnalyzer:
    """装配"OCR 必降级 + 脚本化网关"的混合分析器。"""
    import json

    gateway_stub = _FakeGateway(json.dumps(payload, ensure_ascii=False), payload)
    return VisionAnalyzer(
        gateway=gateway_stub,
        ocr_adapter=TesseractVisionAdapter(engine=_BrokenOcrEngine()),
    )


# 跨类型生存用例：模型结构化区域 + OCR 降级版面区域（image/text_block）空间重叠
_CROSS_TYPE_CASES = [
    ("table", {"table": [["x", "y"]]}),
    ("chart", {"relations": [{"type": "bar", "height_rank": 1}]}),
    ("flowchart", {"relations": [{"type": "connector", "from": "a", "to": "b", "orientation": "h"}]}),
    ("text_block", {"text": "模型识别的文本块"}),
]


@pytest.mark.parametrize("kind,extra", _CROSS_TYPE_CASES, ids=[c[0] for c in _CROSS_TYPE_CASES])
def test_cross_type_regions_survive_degraded_ocr(kind, extra):
    """D-087 回归：OCR 降级的 image/text_block 不得吞掉模型的结构化区域。

    审计实测（无 tesseract 环境）：模型 table 与 OCR 降级区域 IoU ≥ 0.3
    被跨类型误删，table 计数 0。修复后同类才去重，跨类型一律保留。
    """
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    region = {"region_id": f"g-{kind}", "kind": kind, "bbox": [0.05, 0.25, 0.9, 0.3]}
    region.update(extra)
    analyzer = _degraded_ocr_analyzer({"regions": [region]})
    analysis = analyzer.analyze_detailed(_table_image(), "image/png")
    kinds = [r.kind for r in analysis.regions]
    assert kinds.count(kind) == 1, f"{kind} 被跨类型误删：{kinds}"
    assert "image" in kinds  # OCR 降级版面仍在（显式降级，不静默）
    assert analysis.meta["degraded"] is True
    assert analysis.meta["gateway_regions"] == 1


def test_table_data_of_deduped_region_not_double_counted():
    """被判重丢弃的模型区域，其 table 数据不得二次计入 tables。"""
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    # 两个同位置 table：第二个应按同类去重丢弃，其表格数据不计入
    payload = {
        "regions": [
            {"region_id": "g-t1", "kind": "table", "bbox": [0.1, 0.1, 0.5, 0.2],
             "table": [["kept"]]},
            {"region_id": "g-t2", "kind": "table", "bbox": [0.12, 0.12, 0.5, 0.2],
             "table": [["dropped"]]},
        ]
    }
    analyzer = _degraded_ocr_analyzer(payload)
    analysis = analyzer.analyze_detailed(_table_image(), "image/png")
    assert [r.kind for r in analysis.regions].count("table") == 1
    assert analysis.tables == [[["kept"]]]


def test_same_type_dedup_preserved_after_fix():
    """同类区域去重规则不受修复影响（不能把判重整个关掉）。"""
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    # OCR 产出 table 区域，模型同位置 table 应被去重（保留 OCR 的）
    analyzer = VisionAnalyzer(gateway=_FakeGateway(
        '{"regions": [{"region_id": "g-t", "kind": "table", "bbox": [0.03, 0.2, 0.95, 0.25], '
        '"table": [["model"]]}]}',
        {"regions": [{"region_id": "g-t", "kind": "table", "bbox": [0.03, 0.2, 0.95, 0.25],
                      "table": [["model"]]}]},
    ))
    analysis = analyzer.analyze_detailed(_table_image(), "image/png")
    assert [r.kind for r in analysis.regions].count("table") == 1
    assert analysis.tables and analysis.tables[0][0][0] != "model"  # 保留 OCR 表格数据


def test_vision_analyzer_gateway_error_not_blocking():
    if not _has_pillow():
        pytest.skip("PIL 未安装")

    class _BrokenGateway:
        def vision(self, messages, images, **kwargs):
            raise RuntimeError("网关内部错误")

    analyzer = VisionAnalyzer(gateway=_BrokenGateway())
    analysis = analyzer.analyze_detailed(_text_image(), "image/png")
    assert analysis.regions  # OCR 结果不受影响
    assert "网关内部错误" in analysis.meta["gateway_error"]
    assert analysis.meta["gateway_regions"] == 0


# ---------- 12 图片摄取 ----------

def test_ingest_image_with_ocr(kernel, project):
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    ingestor = EvidenceIngestor(kernel)
    result = ingestor.ingest(
        project.project_id, _table_image(), "quote.png", "image/png"
    )
    assert result["analysis"]["engine"] == "tesseract"
    assert result["analysis"]["degraded"] is False
    assert result["analysis"]["tables"] == 1
    evidence = kernel.get_evidence(result["evidence_id"])
    assert evidence.extraction_meta["engine"] == "tesseract"
    assert any(r.kind == "table" for r in evidence.regions)
    assert "venue" in evidence.extracted_text
    assert result["fact_candidates"]  # OCR 文本生成事实候选


def test_ingest_image_degrades_without_ocr(kernel, project, monkeypatch):
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    analyzer = default_vision_analyzer()
    monkeypatch.setattr(analyzer.ocr.engine, "available", lambda: False)
    ingestor = EvidenceIngestor(kernel, vision_adapter=analyzer)
    result = ingestor.ingest(
        project.project_id, _text_image(), "note.png", "image/png"
    )
    assert result["analysis"]["degraded"] is True
    evidence = kernel.get_evidence(result["evidence_id"])
    assert evidence.regions  # 本地版面兜底，regions 非空
    assert evidence.extraction_meta["degraded"] is True


# ---------- 13 本地适配器兼容 ----------

def test_local_vision_adapter_still_works():
    if not _has_pillow():
        pytest.skip("PIL 未安装")
    regions = LocalVisionAdapter().analyze(_text_image(), "image/png")
    assert any(r.kind == "image" for r in regions)
    assert any(r.kind == "text_block" for r in regions)


# ---------- 14 SQLite 隔离（F-09 回归） ----------

def test_sqlite_evidence_regions_roundtrip(tmp_path):
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    config = {
        "storage": {
            "backend": "sqlite",
            "db_url": f"sqlite:///{tmp_path / 'vision.db'}",
            "object_dir": str(tmp_path / "objects"),
        }
    }
    kernel = SdaKernel(config=config)
    ingestor = EvidenceIngestor(kernel)
    p1 = kernel.create_project("视觉项目一")
    p2 = kernel.create_project("视觉项目二")
    r1 = ingestor.ingest(p1.project_id, _table_image(), "t1.png", "image/png")
    ingestor.ingest(p2.project_id, _table_image(), "t2.png", "image/png")
    assert len(kernel.list_evidence(p1.project_id)) == 1
    assert len(kernel.list_evidence(p2.project_id)) == 1
    evidence = kernel.get_evidence(r1["evidence_id"])
    assert any(r.kind == "table" for r in evidence.regions)
    assert evidence.extraction_meta["engine"] == "tesseract"
    # 删除项目级联清理证据
    kernel.delete_project(p2.project_id)
    assert kernel.list_evidence(p2.project_id) == []


# ---------- 15 API ----------

def test_api_upload_image_evidence(kernel, project):
    if not _has_tesseract():
        pytest.skip("tesseract 不可用")
    from fastapi.testclient import TestClient

    from senta.api.app import create_app
    from senta.core.config import load_config

    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    client = TestClient(create_app(config))
    auth = {"X-API-Key": "test-key"}
    created = client.post("/v1/projects", json={"name": "视觉 API 项目"}, headers=auth)
    project_id = created.json()["data"]["project_id"]
    resp = client.post(
        f"/v1/projects/{project_id}/evidence",
        files={"file": ("quote.png", _table_image(), "image/png")},
        headers=auth,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()["data"]
    assert body["analysis"]["engine"] == "tesseract"
    assert body["analysis"]["tables"] == 1
    detail = client.get(f"/v1/evidence/{body['evidence_id']}", headers=auth)
    assert detail.status_code == 200
    evidence = detail.json()["data"]
    assert any(r["kind"] == "table" for r in evidence["regions"])
    assert evidence["extraction_meta"]["engine"] == "tesseract"
