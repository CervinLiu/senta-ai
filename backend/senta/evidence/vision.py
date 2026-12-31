"""VisionAdapter：图片不只是 OCR——保留版面、表格、区域、关系和视觉对象（SDA-EVID-002）。

三层结构：
- 接口层：VisionAdapter 协议（analyze 返回区域列表；analyze_detailed 附带表格/关系/元信息）；
- OCR 层：TesseractVisionAdapter 经 OcrEngine 取词级坐标，做版面分块、
  表格（框线网格 + 单元格归属）、图表（连通块 + 标签/柱条）、流程图（形状 + 连接线）
  与视觉关系（题注/方位）结构化；
- 模型层：GatewayVisionAdapter 经 ModelGateway 调用视觉能力（结构化校验 + 失败降级）；
- 编排层：VisionAnalyzer 混合 OCR（确定性文本/结构）与模型（语义补充），
  任一引擎失败不静默——降级结果与原因写入 meta。

本地分析器 LocalVisionAdapter 保持无依赖确定性版面分割（行投影），作为最终兜底。
"""

from __future__ import annotations

import base64
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from senta.core.errors import ValidationError
from senta.domain.evidence import EvidenceRegion
from senta.evidence.ocr import OcrEngine
from senta.evidence.schemas import VisionAnalysisResult, VisionRegionSpec

# 表格框线的最小长度（占页面宽/高比例），避免把噪声当框线
_MIN_RULE_RATIO = 0.04
# 图表/形状连通块面积阈值（占页面比例）
_BLOB_MIN_RATIO = 0.02


@dataclass
class VisionAnalysis:
    """视觉分析完整结果：区域（含表格/关系）+ 顶层表格/关系 + 元信息。"""

    regions: list[EvidenceRegion] = field(default_factory=list)
    tables: list[list[list[str]]] = field(default_factory=list)
    relations: list[dict] = field(default_factory=list)
    meta: dict = field(default_factory=dict)


class VisionAdapter(ABC):
    name = "vision-abstract"

    @abstractmethod
    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]: ...

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> VisionAnalysis:
        """默认实现：包一层 analyze；子类可覆盖以提供表格/关系/元信息。"""
        regions = self.analyze(raw, mime_type)
        return VisionAnalysis(
            regions=regions,
            tables=[r.table for r in regions if r.table],
            relations=_flatten_relations(regions),
            meta={"adapter": self.name},
        )


# ---------- 几何工具 ----------

def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _bbox_of(left: float, top: float, width: float, height: float,
             page_w: float, page_h: float) -> list[float]:
    """像素盒 → 归一化 [x, y, w, h]，越界裁剪。"""
    x = _clamp01(left / page_w) if page_w else 0.0
    y = _clamp01(top / page_h) if page_h else 0.0
    w = _clamp01(width / page_w) if page_w else 1.0
    h = _clamp01(height / page_h) if page_h else 1.0
    w = min(w, 1.0 - x)
    h = min(h, 1.0 - y)
    return [round(x, 4), round(y, 4), round(w, 4), round(h, 4)]


def _iou(a: list[float], b: list[float]) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x0, y0 = max(ax, bx), max(ay, by)
    x1, y1 = min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


def _duplicate_region(candidate: EvidenceRegion, existing: list[EvidenceRegion]) -> bool:
    """判重：仅同类型区域按 IoU ≥ 0.3 去重（D-087，1.0.16 修复跨类型误删）。

    修复前的问题：合并时对全部既有区域按 IoU 判重，不看类型——OCR 降级产生的
    整页 image 区域（或 text_block 带）会把模型识别的 table/chart/flowchart
    当作"重复"删掉，结构化结果静默丢失（test_vision_analyzer_merges_and_dedups
    在无 tesseract 环境实测失败：table 计数 0）。

    规则：
    - 同类型（table↔table、chart↔chart…）：IoU ≥ 0.3 判重，保留先到者
      （OCR 确定性结构优先，模型区域之间也按同规则去重）；
    - 不同类型：空间重叠是包含关系而非重复，一律保留——image 只是背景，
      不得覆盖结构化区域（table/chart/flowchart/shape）；text_block 与
      table 重叠不删 table。
    """
    for region in existing:
        if region.kind != candidate.kind:
            continue
        if _iou(region.bbox, candidate.bbox) >= 0.3:
            return True
    return False


def _cluster_positions(values: list[float], tolerance: float) -> list[float]:
    """一维位置聚类（取簇均值）：用于框线行列合并。"""
    if not values:
        return []
    ordered = sorted(values)
    clusters: list[list[float]] = [[ordered[0]]]
    for value in ordered[1:]:
        if value - clusters[-1][-1] <= tolerance:
            clusters[-1].append(value)
        else:
            clusters.append([value])
    return [sum(c) / len(c) for c in clusters]


def _flatten_relations(regions: list[EvidenceRegion]) -> list[dict]:
    """把各区域 relations 摊平为顶层关系列表（补 from 字段，便于消费）。"""
    flat: list[dict] = []
    for region in regions:
        for relation in region.relations:
            entry = dict(relation)
            entry.setdefault("from", region.region_id)
            flat.append(entry)
    return flat


class LocalVisionAdapter(VisionAdapter):
    """确定性本地版面分析：无网络、无模型、无第三方依赖。

    对 PNG/JPEG 等位图：按行像素投影估计文本行区域；
    同时输出整页区域与文本块占位，保证区域数据结构完整。
    """

    name = "local-vision"

    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]:
        width, height = self._image_size(raw)
        regions: list[EvidenceRegion] = [
            EvidenceRegion(
                region_id="page-1", kind="image", bbox=[0.0, 0.0, 1.0, 1.0],
                confidence=1.0, source=self.name,
            )
        ]
        if width and height:
            # 粗略行投影：按位图像素亮度估计文本行带（每带约占 8% 高度）
            bands = self._row_bands(raw, width, height)
            for index, (y0, y1) in enumerate(bands):
                regions.append(
                    EvidenceRegion(
                        region_id=f"band-{index + 1}",
                        kind="text_block",
                        bbox=[0.0, y0 / height, 1.0, y1 / height],
                        text=f"（本地版面分析：第 {index + 1} 个内容带，待 OCR/视觉模型细化）",
                        confidence=0.4,
                        source=self.name,
                    )
                )
        return regions

    def _image_size(self, raw: bytes) -> tuple[int, int]:
        try:
            import struct

            if raw[:8] == b"\x89PNG\r\n\x1a\n" and len(raw) >= 24:
                width, height = struct.unpack(">II", raw[16:24])
                return width, height
        except Exception:
            pass
        return 0, 0

    def _row_bands(self, raw: bytes, width: int, height: int) -> list[tuple[int, int]]:
        """按 PNG 像素行投影估计内容带（仅解压必要行，限制计算量）。"""
        try:
            import zlib

            pos = 8
            idat = b""
            while pos < len(raw):
                length = int.from_bytes(raw[pos : pos + 4], "big")
                ctype = raw[pos + 4 : pos + 8]
                data = raw[pos + 8 : pos + 8 + length]
                if ctype == b"IDAT":
                    idat += data
                pos += 12 + length
            decoded = zlib.decompress(idat)
            # PNG 每行 = 1 过滤字节 + width*3（RGB 近似）
            stride = width * 3 + 1
            bands: list[tuple[int, int]] = []
            in_band = False
            start = 0
            for y in range(min(height, 400)):
                row = decoded[y * stride : (y + 1) * stride]
                if len(row) < stride:
                    break
                pixels = row[1:]
                dark = sum(1 for i in range(0, len(pixels) - 2, 3)
                           if (pixels[i] + pixels[i + 1] + pixels[i + 2]) / 3 < 200)
                if dark > max(1, width // 50):
                    if not in_band:
                        in_band, start = True, y
                elif in_band:
                    in_band = False
                    if y - start >= 4:
                        bands.append((start, y))
            if in_band:
                bands.append((start, min(height, 400)))
            return bands[:12]
        except Exception:
            return []


# ---------- 像素分析（PIL 可选；缺失时跳过图表/流程图检测） ----------

@dataclass
class _Component:
    """下采样墨迹掩码的连通块。"""

    comp_id: int
    x0: int
    y0: int
    x1: int
    y1: int
    area: int

    @property
    def width(self) -> int:
        return self.x1 - self.x0 + 1

    @property
    def height(self) -> int:
        return self.y1 - self.y0 + 1

    @property
    def fill_ratio(self) -> float:
        box = self.width * self.height
        return self.area / box if box else 0.0

    @property
    def aspect(self) -> float:
        return self.width / self.height if self.height else 0.0


def _ink_components(
    raw: bytes, max_width: int = 400
) -> tuple[list[_Component], int, int, list[int]] | None:
    """图片 → 下采样二值墨迹连通块（RLE + 并查集，单趟扫描，纯 Python）。

    返回 (连通块列表, 网格宽, 网格高, 灰度像素列表)；像素列表供列投影（柱条）使用。
    PIL 缺失或图片不可解析时返回 None（调用方降级，不静默）。
    """
    try:
        from PIL import Image
    except ImportError:
        return None
    try:
        image = Image.open(__import__("io").BytesIO(raw)).convert("L")
    except Exception:
        return None
    width, height = image.size
    if width <= 0 or height <= 0:
        return None
    scale = min(1.0, max_width / width)
    if scale < 1.0:
        image = image.resize((max(1, int(width * scale)), max(1, int(height * scale))))
    grid_w, grid_h = image.size
    pixels = list(image.getdata())
    threshold = 200
    parent = list(range(grid_w * grid_h))  # 细胞即节点：y*grid_w+x

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)

    # 单趟扫描：逐行提取墨迹段，与上一行的重叠段合并（并查集）
    all_runs: list[tuple[int, int, int, int]] = []  # (y, start, end, root)
    prev_runs: list[tuple[int, int, int]] = []
    for y in range(grid_h):
        row = pixels[y * grid_w : (y + 1) * grid_w]
        runs: list[tuple[int, int, int]] = []
        x = 0
        while x < grid_w:
            if row[x] < threshold:
                start = x
                while x < grid_w and row[x] < threshold:
                    x += 1
                node = y * grid_w + start
                parent[node] = node
                root = node
                for p_start, p_end, p_root in prev_runs:
                    if p_end >= start and p_start <= x - 1:
                        union(root, p_root)
                        root = find(root)
                runs.append((start, x - 1, root))
            else:
                x += 1
        all_runs.extend((y, start, end, root) for start, end, root in runs)
        prev_runs = runs

    # 按根聚合连通块
    boxes: dict[int, list[int]] = {}
    for y, start, end, root in all_runs:
        root = find(root)
        box = boxes.setdefault(root, [start, y, end, y, 0])
        box[0] = min(box[0], start)
        box[1] = min(box[1], y)
        box[2] = max(box[2], end)
        box[3] = max(box[3], y)
        box[4] += end - start + 1
    components = [
        _Component(index, x0, y0, x1, y1, area)
        for index, (x0, y0, x1, y1, area) in enumerate(
            (box for _root, box in sorted(boxes.items())), start=1
        )
    ]
    return components, grid_w, grid_h, pixels


class TesseractVisionAdapter(VisionAdapter):
    """OCR 版面结构化：词级坐标 → 文本块/表格/图表/流程图/视觉关系。

    引擎失败不抛出到摄取链路：降级 LocalVisionAdapter 并把原因写进 meta
    （降级是显式信息，不是静默失败）。
    """

    name = "tesseract-vision"

    def __init__(self, engine: OcrEngine | None = None) -> None:
        self.engine = engine or OcrEngine()
        self._local = LocalVisionAdapter()

    # ---------- 主入口 ----------

    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]:
        return self.analyze_detailed(raw, mime_type).regions

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> VisionAnalysis:
        try:
            return self._analyze_with_ocr(raw, mime_type)
        except ValidationError as exc:
            return self._degraded(raw, str(exc))

    def _degraded(self, raw: bytes, reason: str) -> VisionAnalysis:
        regions = self._local.analyze(raw)
        return VisionAnalysis(
            regions=regions,
            tables=[],
            relations=_flatten_relations(regions),
            meta={
                "adapter": self.name,
                "engine": "none",
                "degraded": True,
                "degrade_reason": reason,
            },
        )

    def _analyze_with_ocr(self, raw: bytes, mime_type: str = "") -> VisionAnalysis:
        rows = self.engine.image_to_rows(raw, mime_type)
        page_w, page_h = self._page_size(raw)
        if not page_w or not page_h:
            raise ValidationError("无法解析图片尺寸（PIL 不可用或文件损坏）")

        words = [r for r in rows if r["text"].strip() and r["conf"] >= 0]
        graphics = [r for r in rows if not r["text"].strip() and r["conf"] >= 0]
        h_lines, v_lines = self._ruling_lines(graphics, page_w, page_h)

        regions: list[EvidenceRegion] = [
            EvidenceRegion(
                region_id="page-1", kind="image", bbox=[0.0, 0.0, 1.0, 1.0],
                confidence=1.0, source=self.name,
            )
        ]
        consumed: set[int] = set()  # 已归入表格/图表的 word 行下标

        # ---- 表格：框线网格 + 单元格归属 ----
        grids = self._table_grids(h_lines, v_lines, page_w, page_h)
        tables: list[list[list[str]]] = []
        for index, grid in enumerate(grids):
            rows_cells, cell_words = self._grid_cells(grid, words, page_w, page_h)
            consumed |= cell_words
            if len(rows_cells) < 2 or len(rows_cells[0]) < 2:
                continue  # 不是完整网格，不当表格
            if sum(1 for row in rows_cells for cell in row if cell) < 3:
                continue
            tables.append(rows_cells)
            regions.append(
                EvidenceRegion(
                    region_id=f"table-{index + 1}",
                    kind="table",
                    bbox=grid["bbox"],
                    table=rows_cells,
                    text="；".join(",".join(row) for row in rows_cells)[:2000],
                    confidence=0.75,
                    source=self.name,
                )
            )

        # ---- 像素分析：图表 / 流程图 ----
        pixel = _ink_components(raw)
        charts = 0
        shape_count = 0
        connector_count = 0
        if pixel is not None:
            comps, grid_w, grid_h, pixels = pixel
            (charts, shape_count, connector_count,
             chart_regions, chart_words) = self._graphic_regions(
                comps, grid_w, grid_h, pixels, words, page_w, page_h
            )
            regions.extend(chart_regions)
            consumed |= chart_words

        # ---- 文本块：按 OCR 行分组（版面级粒度，排除已归属表格/图表的词） ----
        lines: dict[tuple[int, int, int], list[dict]] = {}
        for index, word in enumerate(words):
            if index in consumed:
                continue
            key = (word["block_num"], word["par_num"], word["line_num"])
            lines.setdefault(key, []).append(word)
        text_regions: list[EvidenceRegion] = []
        for order, (key, group) in enumerate(
            sorted(lines.items(), key=lambda kv: min(w["top"] for w in kv[1])), start=1
        ):
            left = min(w["left"] for w in group)
            top = min(w["top"] for w in group)
            right = max(w["left"] + w["width"] for w in group)
            bottom = max(w["top"] + w["height"] for w in group)
            conf = sum(w["conf"] for w in group) / len(group) / 100.0
            confidence = round(min(1.0, max(0.0, conf)), 3)
            # 低置信度不能只写个数字等人去猜：如实标不确定，上层据此提示核对
            low_confidence = confidence < 0.6
            text_regions.append(
                EvidenceRegion(
                    region_id=f"line-{order}",
                    kind="text_block",
                    bbox=_bbox_of(left, top, right - left, bottom - top, page_w, page_h),
                    text=" ".join(w["text"] for w in group)[:2000],
                    confidence=confidence,
                    uncertain=low_confidence,
                    uncertainty_reason=f"OCR 置信度偏低（{confidence:.2f}）" if low_confidence else "",
                    source=self.name,
                )
            )
        regions.extend(text_regions)

        # ---- 视觉关系：题注/方位 ----
        graphic_regions = [r for r in regions if r.kind in ("chart", "table", "flowchart")]
        for region in text_regions:
            for target in graphic_regions:
                if _is_caption_below(region.bbox, target.bbox):
                    region.relations.append(
                        {"type": "caption_of", "target": target.region_id}
                    )

        meta = {
            "adapter": self.name,
            "engine": "tesseract",
            "engine_version": self.engine.version(),
            "languages": self.engine.languages(),
            "psm": self.engine.psm,
            "image": {"width": page_w, "height": page_h},
            "words": len(words),
            "text_blocks": len(text_regions),
            "tables": len(tables),
            "charts": charts,
            "shapes": shape_count,
            "connectors": connector_count,
            "ruling_lines": len(h_lines) + len(v_lines),
            "pixel_analysis": pixel is not None,
            "degraded": False,
        }
        return VisionAnalysis(
            regions=regions, tables=tables,
            relations=_flatten_relations(regions), meta=meta,
        )

    # ---------- 页面尺寸 ----------

    @staticmethod
    def _page_size(raw: bytes) -> tuple[int, int]:
        try:
            import io

            from PIL import Image
        except ImportError:
            return 0, 0
        try:
            with Image.open(io.BytesIO(raw)) as image:
                return image.size
        except Exception:
            return 0, 0

    # ---------- 框线 ----------

    @staticmethod
    def _ruling_lines(
        graphics: list[dict], page_w: int, page_h: int
    ) -> tuple[list[dict], list[dict]]:
        """OCR 把长直线也当"词"返回（文本为空、极端长宽比）：框线/连接线来源。"""
        h_lines: list[dict] = []
        v_lines: list[dict] = []
        for row in graphics:
            width, height = row["width"], row["height"]
            if width <= 0 or height <= 0:
                continue
            if width / height >= 6 and width >= _MIN_RULE_RATIO * page_w:
                h_lines.append({
                    "x0": row["left"], "x1": row["left"] + width,
                    "y": row["top"] + height / 2, "length": width, "orientation": "h",
                })
            elif height / width >= 6 and height >= _MIN_RULE_RATIO * page_h:
                v_lines.append({
                    "y0": row["top"], "y1": row["top"] + height,
                    "x": row["left"] + width / 2, "length": height, "orientation": "v",
                })
        return h_lines, v_lines

    # ---------- 表格网格 ----------

    def _table_grids(self, h_lines: list[dict], v_lines: list[dict],
                     page_w: int, page_h: int) -> list[dict]:
        """框线聚类成网格：横线按 y 聚类、竖线按 x 聚类，相交框线并查集成组。"""
        h_ys = _cluster_positions([line["y"] for line in h_lines], max(2.0, page_h * 0.005))
        v_xs = _cluster_positions([line["x"] for line in v_lines], max(2.0, page_w * 0.005))
        if len(h_ys) < 2 or len(v_xs) < 2:
            return []

        # 并查集：横线与在其 x 范围内的竖线相交 → 同一网格
        line_ids = list(range(len(h_lines) + len(v_lines)))
        parent = list(line_ids)

        def find(node: int) -> int:
            while parent[node] != node:
                parent[node] = parent[parent[node]]
                node = parent[node]
            return node

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)

        for h_index, h_line in enumerate(h_lines):
            for v_index, v_line in enumerate(v_lines):
                if (h_line["x0"] - 2 <= v_line["x"] <= h_line["x1"] + 2
                        and v_line["y0"] - 2 <= h_line["y"] <= v_line["y1"] + 2):
                    union(h_index, len(h_lines) + v_index)

        groups: dict[int, list[int]] = {}
        for node in line_ids:
            groups.setdefault(find(node), []).append(node)

        grids: list[dict] = []
        for members in groups.values():
            gh = [h_lines[i] for i in members if i < len(h_lines)]
            gv = [v_lines[i - len(h_lines)] for i in members if i >= len(h_lines)]
            if len(gh) < 2 or len(gv) < 2:
                continue
            gh_ys = _cluster_positions([line["y"] for line in gh], max(2.0, page_h * 0.005))
            gv_xs = _cluster_positions([line["x"] for line in gv], max(2.0, page_w * 0.005))
            if len(gh_ys) < 2 or len(gv_xs) < 2:
                continue
            x0, x1 = min(gv_xs), max(gv_xs)
            y0, y1 = min(gh_ys), max(gh_ys)
            if (x1 - x0) < 0.05 * page_w or (y1 - y0) < 0.03 * page_h:
                continue  # 网格过小，不当表格
            grids.append({
                "rows": gh_ys, "cols": gv_xs,
                "bbox": _bbox_of(x0, y0, x1 - x0, y1 - y0, page_w, page_h),
                "lines": gh + gv,
            })
        return grids

    @staticmethod
    def _grid_cells(grid: dict, words: list[dict],
                    page_w: int, page_h: int) -> tuple[list[list[str]], set[int]]:
        """把词按中心点归入网格单元格；返回 (行×列文本, 消耗的词下标)。"""
        rows, cols = grid["rows"], grid["cols"]
        cells: list[list[list[str]]] = [[[] for _ in range(len(cols) - 1)]
                                        for _ in range(len(rows) - 1)]
        consumed: set[int] = set()
        for index, word in enumerate(words):
            cx = word["left"] + word["width"] / 2
            cy = word["top"] + word["height"] / 2
            row_idx = next((i for i in range(len(rows) - 1)
                            if rows[i] <= cy < rows[i + 1]), None)
            col_idx = next((j for j in range(len(cols) - 1)
                            if cols[j] <= cx < cols[j + 1]), None)
            if row_idx is None or col_idx is None:
                continue  # 网格外的词不属于表格
            cells[row_idx][col_idx].append(word["text"])
            consumed.add(index)
        table = [[" ".join(cell) for cell in row] for row in cells]
        return table, consumed

    # ---------- 图表 ----------

    def _graphic_regions(self, comps: list[_Component], grid_w: int, grid_h: int,
                         pixels: list[int], words: list[dict], page_w: int, page_h: int
                         ) -> tuple[int, int, int, list[EvidenceRegion], set[int]]:
        """大连通块 → 流程图（投影签名）/ 图表 / 嵌入图片；提取标签、柱条与连接关系。"""
        total = grid_w * grid_h
        charts = 0
        shape_count = 0
        connector_count = 0
        regions: list[EvidenceRegion] = []
        consumed: set[int] = set()
        for seq, comp in enumerate(comps, start=1):
            area_ratio = comp.area / total if total else 0.0
            if area_ratio < _BLOB_MIN_RATIO or comp.fill_ratio < 0.15 or comp.aspect > 8:
                continue
            scale_x, scale_y = page_w / grid_w, page_h / grid_h
            bbox = _bbox_of(comp.x0 * scale_x, comp.y0 * scale_y,
                            comp.width * scale_x, comp.height * scale_y, page_w, page_h)
            labels = [
                (index, w) for index, w in enumerate(words)
                if bbox[0] * page_w <= w["left"] + w["width"] / 2 <= (bbox[0] + bbox[2]) * page_w
                and bbox[1] * page_h <= w["top"] + w["height"] / 2 <= (bbox[1] + bbox[3]) * page_h
            ]
            # 流程图优先：投影识别"高柱 + 间隙中部连接线"签名（柱状图的轴在底部，被排除）
            flow = self._flowchart_blob(pixels, grid_w, grid_h, comp, page_w, page_h)
            if flow is not None:
                flow_regions, connector_relations, flow_words = self._flowchart_regions(
                    flow, seq, pixels, grid_w, grid_h, words, page_w, page_h
                )
                regions.extend(flow_regions)
                shape_count += sum(1 for r in flow_regions if r.kind == "shape")
                connector_count += len(connector_relations)
                consumed |= flow_words
                continue
            density = len(labels) / (area_ratio * 100)
            relations: list[dict] = []
            for _index, word in labels:
                relations.append({"type": "label", "text": word["text"]})
            if density >= 0.8:
                regions.append(EvidenceRegion(
                    region_id=f"image-{seq}", kind="image", bbox=bbox,
                    text=None, relations=relations, confidence=0.5, source=self.name,
                ))
                consumed |= {index for index, _w in labels}
                continue
            # 柱条：图表区域内按列投影提取高柱（轴线上细列不计）
            for run in _bar_columns(pixels, grid_w, comp):
                bar_x0 = comp.x0 + run[0]
                bar_x1 = comp.x0 + run[1]
                relations.append({
                    "type": "bar",
                    "bbox": _bbox_of(bar_x0 * scale_x, comp.y0 * scale_y,
                                     (bar_x1 - bar_x0 + 1) * scale_x,
                                     comp.height * scale_y, page_w, page_h),
                    "height_rank": run[2],
                })
            charts += 1
            regions.append(EvidenceRegion(
                region_id=f"chart-{charts}", kind="chart", bbox=bbox,
                text=" ".join(w["text"] for _i, w in labels)[:500] or None,
                relations=relations, confidence=0.55, source=self.name,
            ))
            consumed |= {index for index, _w in labels}
        return charts, shape_count, connector_count, regions, consumed

    # ---------- 流程图 ----------

    def _flowchart_blob(self, pixels: list[int], grid_w: int, grid_h: int,
                        comp: _Component, page_w: int, page_h: int) -> dict | None:
        """连通块内投影识别流程图：≥2 个高柱（候选框）+ 间隙中部有连接线。

        先按列投影（横向流程），不足再按行投影（纵向流程）。
        柱状图的间隙只有底部轴线（不在框的中部带），不会被误判。
        """
        flow = self._flow_axis(pixels, grid_w, grid_h, comp, page_w, page_h, "h")
        if flow is None:
            flow = self._flow_axis(pixels, grid_w, grid_h, comp, page_w, page_h, "v")
        return flow

    def _flow_axis(self, pixels: list[int], grid_w: int, grid_h: int, comp: _Component,
                   page_w: int, page_h: int, orientation: str) -> dict | None:
        """沿一个轴做投影，找"高柱 + 中部连接线"签名；返回框与连接关系或 None。"""
        if orientation == "h":
            profile = [
                sum(1 for y in range(comp.y0, comp.y1 + 1)
                    if pixels[y * grid_w + x] < 200)
                for x in range(comp.x0, comp.x1 + 1)
            ]
            min_box = 0.04 * grid_w
            span = comp.height
        else:
            profile = [
                sum(1 for x in range(comp.x0, comp.x1 + 1)
                    if pixels[y * grid_w + x] < 200)
                for y in range(comp.y0, comp.y1 + 1)
            ]
            min_box = 0.04 * grid_h
            span = comp.width
        max_h = max(profile) if profile else 0
        if max_h < 0.25 * span or max_h < 4:
            return None
        # 高柱连续段（≥60% 峰值、宽度达标）
        runs: list[tuple[int, int]] = []
        index = 0
        while index < len(profile):
            if profile[index] >= 0.6 * max_h:
                start = index
                while index < len(profile) and profile[index] >= 0.6 * max_h:
                    index += 1
                if index - start >= min_box:
                    runs.append((start, index - 1))
            else:
                index += 1
        if len(runs) < 2:
            return None
        boxes: list[dict] = []
        for start, end in runs:
            peak = max(profile[start : end + 1])
            if orientation == "h":
                boxes.append({
                    "x0": comp.x0 + start, "x1": comp.x0 + end,
                    "y0": comp.y1 + 1 - peak, "y1": comp.y1 + 1,
                })
            else:
                boxes.append({
                    "x0": comp.x1 + 1 - peak, "x1": comp.x1 + 1,
                    "y0": comp.y0 + start, "y1": comp.y0 + end,
                })
        # 相邻框间隙中部有墨迹 → 连接线（轴线在底部/边缘，不入中部带）
        connectors: list[tuple[int, int]] = []
        for i in range(len(boxes) - 1):
            if orientation == "h":
                gap_a = range(boxes[i]["x1"] + 1, boxes[i + 1]["x0"])
                band_lo = boxes[i]["y0"] + 0.25 * (boxes[i]["y1"] - boxes[i]["y0"])
                band_hi = boxes[i]["y0"] + 0.75 * (boxes[i]["y1"] - boxes[i]["y0"])
                rows = range(comp.y0, comp.y1 + 1)
                ink = any(
                    pixels[y * grid_w + x] < 200
                    for x in gap_a for y in rows if band_lo <= y <= band_hi
                )
            else:
                gap_a = range(boxes[i]["y1"] + 1, boxes[i + 1]["y0"])
                band_lo = boxes[i]["x0"] + 0.25 * (boxes[i]["x1"] - boxes[i]["x0"])
                band_hi = boxes[i]["x0"] + 0.75 * (boxes[i]["x1"] - boxes[i]["x0"])
                cols = range(comp.x0, comp.x1 + 1)
                ink = any(
                    pixels[y * grid_w + x] < 200
                    for y in gap_a for x in cols if band_lo <= x <= band_hi
                )
            if ink:
                connectors.append((i, i + 1))
        if not connectors:
            return None
        return {"boxes": boxes, "connectors": connectors, "orientation": orientation}

    def _flowchart_regions(self, flow: dict, seq: int, pixels: list[int], grid_w: int,
                           grid_h: int, words: list[dict], page_w: int, page_h: int
                           ) -> tuple[list[EvidenceRegion], list[dict], set[int]]:
        """框 → shape 区域；连接 → connector 关系；汇总 flowchart 区域。"""
        scale_x, scale_y = page_w / grid_w, page_h / grid_h
        regions: list[EvidenceRegion] = []
        shape_ids: list[str] = []
        consumed: set[int] = set()
        for index, box in enumerate(flow["boxes"], start=1):
            bbox = _bbox_of(box["x0"] * scale_x, box["y0"] * scale_y,
                            (box["x1"] - box["x0"] + 1) * scale_x,
                            (box["y1"] - box["y0"]) * scale_y, page_w, page_h)
            inside = [
                (w_index, w) for w_index, w in enumerate(words)
                if bbox[0] * page_w <= w["left"] + w["width"] / 2 <= (bbox[0] + bbox[2]) * page_w
                and bbox[1] * page_h <= w["top"] + w["height"] / 2 <= (bbox[1] + bbox[3]) * page_h
            ]
            shape_id = f"shape-{seq}-{index}"
            shape_ids.append(shape_id)
            regions.append(EvidenceRegion(
                region_id=shape_id, kind="shape", bbox=bbox,
                text=" ".join(w["text"] for _i, w in inside)[:200] or None,
                confidence=0.6, source=self.name,
            ))
            consumed |= {w_index for w_index, _w in inside}
        connector_relations = [
            {"type": "connector", "from": shape_ids[i], "to": shape_ids[j],
             "orientation": flow["orientation"]}
            for i, j in flow["connectors"]
        ]
        x0 = min(b["x0"] for b in flow["boxes"]) * scale_x
        y0 = min(b["y0"] for b in flow["boxes"]) * scale_y
        x1 = max((b["x1"] + 1) for b in flow["boxes"]) * scale_x
        y1 = max((b["y1"] + 1) for b in flow["boxes"]) * scale_y
        regions.append(EvidenceRegion(
            region_id=f"flowchart-{seq}", kind="flowchart",
            bbox=_bbox_of(x0, y0, x1 - x0, y1 - y0, page_w, page_h),
            text=" ".join(r.text or "" for r in regions if r.text)[:500] or None,
            relations=connector_relations, confidence=0.5, source=self.name,
        ))
        return regions, connector_relations, consumed


def _bar_columns(pixels: list[int], grid_w: int, comp: _Component) -> list[tuple[int, int, int]]:
    """图表连通块内按列投影提取柱条：返回 (起始列偏移, 结束列偏移, 高度排名)。

    柱条列墨迹高度 ≥ 区域最大列高的 35%；坐标轴/网格线的细列自然被排除。
    """
    heights: list[int] = []
    for x in range(comp.x0, comp.x1 + 1):
        heights.append(sum(
            1 for y in range(comp.y0, comp.y1 + 1) if pixels[y * grid_w + x] < 200
        ))
    max_h = max(heights) if heights else 0
    if max_h < 3 or len(heights) < 4:
        return []
    threshold = 0.35 * max_h
    runs: list[tuple[int, int, int]] = []  # (start, end, height)
    x = 0
    while x < len(heights):
        if heights[x] >= threshold:
            start = x
            peak = 0
            while x < len(heights) and heights[x] >= threshold:
                peak = max(peak, heights[x])
                x += 1
            if x - start >= 2:
                runs.append((start, x - 1, peak))
        else:
            x += 1
    # 高度排名：1 = 最高（并列按出现顺序）
    order = sorted(range(len(runs)), key=lambda i: (-runs[i][2], i))
    ranks: dict[int, int] = {}
    for rank, index in enumerate(order, start=1):
        ranks[index] = rank
    return [(start, end, ranks[i]) for i, (start, end, _peak) in enumerate(runs)]


def _is_caption_below(text_bbox: list[float], target_bbox: list[float]) -> bool:
    """文本块在目标区域正下方、水平有重叠、垂直间隙小 → 题注关系。"""
    tx, ty, tw, th = text_bbox
    gx, gy, gw, gh = target_bbox
    if ty < gy + gh:  # 不在下方
        return False
    if ty - (gy + gh) > 0.08:
        return False
    overlap = min(tx + tw, gx + gw) - max(tx, gx)
    return overlap >= 0.3 * min(tw, gw)


class GatewayVisionAdapter(VisionAdapter):
    """经 ModelGateway 调用视觉能力（供应商不可见）。

    结构化输出：regions 过 VisionAnalysisResult 校验；校验失败重试一次；
    网关不可用/模型缺失 → 降级本地版面分析（原因写 meta，不静默）。
    """

    name = "gateway-vision"

    def __init__(self, gateway) -> None:
        self.gateway = gateway
        self._local = LocalVisionAdapter()

    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]:
        return self.analyze_detailed(raw, mime_type).regions

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> VisionAnalysis:
        if self.gateway is None:
            return self._degraded(raw, "未装配 ModelGateway")
        data_url = f"data:{mime_type or 'image/png'};base64,{base64.b64encode(raw).decode('ascii')}"
        from senta.core.errors import ModelUnavailableError

        try:
            response = self.gateway.vision(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是版面结构化视觉模型。只输出 JSON：{regions:[{region_id,kind,"
                            "bbox,text,table,relations,confidence}]}。kind 六选一：text_block/"
                            "table/chart/flowchart/shape/image；bbox=[x,y,w,h] 归一化 0-1；"
                            "table 为二维字符串数组；relations 为视觉关系（label/bar/connector/caption_of）。"
                            "保守：看不清的区域不要猜；confidence 反映确信度。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": "提取图片中的版面区域、表格、图表与视觉对象，输出 JSON。",
                    },
                ],
                images=[data_url],
                json_schema=VisionAnalysisResult.model_json_schema(),
                validator=VisionAnalysisResult,
                max_retries=1,
                degrade_to=lambda: {
                    "regions": [
                        r.model_dump(mode="json") for r in self._local.analyze(raw, mime_type)
                    ]
                },
            )
        except ModelUnavailableError as exc:
            return self._degraded(raw, str(exc))
        regions = self._regions_from_response(response)
        return VisionAnalysis(
            regions=regions,
            tables=[r.table for r in regions if r.table],
            relations=_flatten_relations(regions),
            meta={
                "adapter": self.name,
                "engine": "gateway",
                "model": response.model,
                "degraded": response.degraded,
            },
        )

    def _regions_from_response(self, response) -> list[EvidenceRegion]:
        regions: list[EvidenceRegion] = []
        parsed = response.parsed or {}
        for index, item in enumerate(parsed.get("regions", [])):
            spec = VisionRegionSpec.model_validate(item)
            regions.append(
                EvidenceRegion(
                    region_id=spec.region_id or f"gw-{index + 1}",
                    kind=spec.kind,
                    bbox=[round(_clamp01(v), 4) for v in spec.bbox],
                    text=spec.text,
                    table=spec.table,
                    relations=spec.relations,
                    confidence=spec.confidence,
                    source=self.name,
                )
            )
        return regions

    def _degraded(self, raw: bytes, reason: str) -> VisionAnalysis:
        return VisionAnalysis(
            regions=self._local.analyze(raw),
            tables=[],
            relations=[],
            meta={
                "adapter": self.name,
                "engine": "gateway",
                "degraded": True,
                "degrade_reason": reason,
            },
        )


class VisionAnalyzer(VisionAdapter):
    """混合编排：OCR（确定性文本/结构）为主，视觉模型（语义补充）为辅。

    合并规则（D-087，1.0.16）：同类型区域按 IoU ≥ 0.3 判重（保留 OCR 先到者）；
    不同类型区域不互删——image/text_block 与 table/chart/flowchart 的空间重叠
    是包含关系，结构化区域必须保留；被判重区域的表格/关系不重复计入。
    任一引擎失败不静默——meta 记录降级原因。
    """

    name = "vision-analyzer"

    def __init__(self, gateway=None, ocr_adapter: TesseractVisionAdapter | None = None) -> None:
        self.ocr = ocr_adapter or TesseractVisionAdapter()
        self.gateway = GatewayVisionAdapter(gateway) if gateway is not None else None
        self._local = LocalVisionAdapter()

    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]:
        return self.analyze_detailed(raw, mime_type).regions

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> VisionAnalysis:
        ocr_analysis = self.ocr.analyze_detailed(raw, mime_type)
        gateway_analysis: VisionAnalysis | None = None
        gateway_error = ""
        if self.gateway is not None:
            try:
                gateway_analysis = self.gateway.analyze_detailed(raw, mime_type)
            except Exception as exc:  # 模型层失败不阻塞 OCR 结果
                gateway_error = str(exc)
        regions = list(ocr_analysis.regions)
        tables = list(ocr_analysis.tables)
        relations = list(ocr_analysis.relations)
        if gateway_analysis is not None:
            kept: list[EvidenceRegion] = []
            for region in gateway_analysis.regions:
                if _duplicate_region(region, regions):
                    continue
                regions.append(region)
                kept.append(region)
            # 表格/关系只按保留区域计入：被判重丢弃的区域不得二次贡献数据
            tables.extend(r.table for r in kept if r.table)
            relations.extend(_flatten_relations(kept))
        meta = dict(ocr_analysis.meta)
        meta.update({
            "gateway": self.gateway is not None,
            "gateway_error": gateway_error,
            "gateway_regions": len(gateway_analysis.regions) if gateway_analysis else 0,
            # OCR 成功不能把"视觉模型这层失败"盖掉：失败就整体标降级
            "semantic_vision": bool(gateway_analysis is not None and not gateway_error),
        })
        if gateway_error:
            meta["degraded"] = True
            meta["degrade_reason"] = f"视觉模型层失败，仅保留 OCR/版面结果：{gateway_error}"
        elif self.gateway is None:
            meta.setdefault("degrade_reason", "未配置视觉模型，仅 OCR/版面解析")
        if not ocr_analysis.regions and not regions:
            # OCR 与模型双空：本地版面兜底，确保 regions 非空
            regions = self._local.analyze(raw, mime_type)
            meta["fallback"] = "local-vision"
        return VisionAnalysis(regions=regions, tables=tables, relations=relations, meta=meta)


def default_vision_analyzer(gateway=None) -> VisionAnalyzer:
    """摄取/API 默认视觉装配：OCR + 网关视觉（如有）混合。"""
    return VisionAnalyzer(gateway=gateway)
