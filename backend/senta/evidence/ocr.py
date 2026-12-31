"""OCR 引擎（SDA-EVID-002）：tesseract CLI 封装，词级坐标 + 置信度。

- 引擎不可用或调用失败时明确报错（与 document.py 的 pypdf 模式一致），不静默返回空结果；
- 语言自动探测：默认 eng；存在 chi_sim traineddata 时自动追加，可用 languages 参数覆盖；
- 输出 TSV 行字典（level/page/block/par/line/word/left/top/width/height/conf/text），
  版面、表格、图表、视觉关系结构化由 vision.py 消费；
- 只依赖 tesseract 可执行文件（leptonica 直接读 PNG/JPEG/TIFF/BMP 等），不引第三方 OCR 库。
"""

from __future__ import annotations

import shutil
import subprocess
from typing import Any

from senta.core.errors import ValidationError

# TSV 输出列（tesseract tsv 配置的固定顺序）
_TSV_COLUMNS = (
    "level", "page_num", "block_num", "par_num", "line_num", "word_num",
    "left", "top", "width", "height", "conf", "text",
)
_TSV_HEADER = "\t".join(_TSV_COLUMNS)


class OcrEngine:
    """tesseract 命令行封装。二进制缺失/调用失败一律显式报错。"""

    def __init__(
        self,
        binary: str = "tesseract",
        languages: list[str] | None = None,
        psm: int = 3,
        timeout_seconds: int = 60,
    ) -> None:
        self.binary = binary
        self.psm = psm
        self.timeout = timeout_seconds
        self._languages = languages
        self._available: bool | None = None
        self._installed_languages: list[str] | None = None

    # ---------- 能力探测 ----------

    def available(self) -> bool:
        """二进制存在且至少一种可用语言（结果缓存，重复探测零成本）。"""
        if self._available is None:
            self._available = (
                shutil.which(self.binary) is not None and bool(self.installed_languages())
            )
        return self._available

    def installed_languages(self) -> list[str]:
        if self._installed_languages is None:
            if shutil.which(self.binary) is None:
                self._installed_languages = []
            else:
                try:
                    proc = subprocess.run(
                        [self.binary, "--list-langs"],
                        capture_output=True, text=True, timeout=20, check=False,
                    )
                    lines = [ln.strip() for ln in proc.stdout.splitlines()[1:] if ln.strip()]
                    self._installed_languages = lines
                except (OSError, subprocess.SubprocessError):
                    self._installed_languages = []
        return self._installed_languages

    def languages(self) -> str:
        """实际使用的 -l 参数：显式配置优先，否则 eng（+chi_sim 若已安装）。"""
        if self._languages:
            return "+".join(self._languages)
        installed = self.installed_languages()
        chosen = [lang for lang in ("eng", "chi_sim") if lang in installed]
        return "+".join(chosen) if chosen else "eng"

    def version(self) -> str:
        if shutil.which(self.binary) is None:
            return ""
        try:
            proc = subprocess.run(
                [self.binary, "--version"], capture_output=True, text=True, timeout=20, check=False
            )
            return proc.stdout.splitlines()[0].strip() if proc.stdout else ""
        except (OSError, subprocess.SubprocessError):
            return ""

    # ---------- 识别 ----------

    def image_to_rows(self, raw: bytes, mime_type: str = "") -> list[dict[str, Any]]:
        """图片字节 → TSV 行字典列表。引擎缺失/失败显式报错，由调用方决定降级。"""
        if not raw:
            raise ValidationError("OCR 输入为空（raw 不可为空）")
        if not self.available():
            raise ValidationError(
                "OCR 引擎不可用：未找到 tesseract 可执行文件或无可用语言包"
                "（安装示例：apt-get install tesseract-ocr tesseract-ocr-chi-sim）"
            )
        command = [
            self.binary, "stdin", "stdout",
            "-l", self.languages(), "--psm", str(self.psm), "tsv",
        ]
        try:
            proc = subprocess.run(
                command, input=raw, capture_output=True, timeout=self.timeout, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise ValidationError(f"OCR 超时（>{self.timeout}s）") from exc
        except OSError as exc:
            raise ValidationError(f"OCR 引擎调用失败: {exc}") from exc
        if proc.returncode != 0:
            stderr = (proc.stderr or b"").decode("utf-8", errors="replace").strip()
            raise ValidationError(
                f"OCR 识别失败（exit {proc.returncode}）: {stderr[:200]}"
                f"（mime={mime_type or 'unknown'}，如为不支持格式请先转 PNG/JPEG）"
            )
        return self._parse_tsv(proc.stdout.decode("utf-8", errors="replace"))

    @staticmethod
    def _parse_tsv(text: str) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        lines = text.splitlines()
        if not lines or lines[0].split("\t")[:2] != ["level", "page_num"]:
            # 表头缺失说明输出异常（例如语言包损坏），按失败处理
            raise ValidationError("OCR 输出缺少 TSV 表头，识别结果不可信")
        for line in lines[1:]:
            parts = line.split("\t")
            if len(parts) != len(_TSV_COLUMNS):
                continue
            row = dict(zip(_TSV_COLUMNS, parts))
            for key in ("level", "page_num", "block_num", "par_num", "line_num", "word_num"):
                row[key] = int(row[key])
            for key in ("left", "top", "width", "height"):
                row[key] = int(row[key])
            try:
                row["conf"] = float(row["conf"])
            except ValueError:
                row["conf"] = -1.0
            rows.append(row)
        return rows
