"""统计水印（SDA-PRV-001，1.0.16）：文本水印嵌入与检测。

机制（零宽字符统计水印）：
- 头部比特段：文本起始处插入 16 位零宽字符编码（按密钥确定性派生）；
- 锚点冗余：文本的空白/标点位置再循环嵌入同一比特序列（抗裁剪）；
- 检测：提取零宽序列 → 与密钥派生序列比对 → 置信度 = 匹配位比例；
- 置信度低于阈值时只标注"低置信度"，不阻断（允许被复制/改写后仍被使用）；
- 内容哈希（含零宽字符原文）由签名信封覆盖——因此"手打隐藏字符伪造水印"
  会因哈希不匹配被验签拦下（禁隐藏字符伪造）。

不变式：同一 key + 同一文本 → 同一水印（确定性，可复现）。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

# 承载比特的零宽字符（0/1 两种取值）
_BIT_ZERO = "\u200b"   # ZERO WIDTH SPACE
_BIT_ONE = "\u2060"    # WORD JOINER
# 变体选择符（冗余层，提升抗裁剪能力，不承载比特）
_VARIATION = "\ufe0f"  # VARIATION SELECTOR-16

_ZERO_WIDTH_CHARS = (_BIT_ZERO, _BIT_ONE)

# 承载水印的位置：空白与标点之后
_ANCHOR_RE = re.compile(r"(?<=[\s，。、；：,.!?！？])")


@dataclass
class WatermarkDetection:
    """水印检测结果。"""

    found: bool
    confidence: float
    watermark_id: str = ""
    low_confidence: bool = False
    bits_matched: int = 0
    bits_total: int = 0
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "found": self.found,
            "confidence": round(self.confidence, 4),
            "watermark_id": self.watermark_id,
            "low_confidence": self.low_confidence,
            "bits_matched": self.bits_matched,
            "bits_total": self.bits_total,
            "notes": list(self.notes),
        }


def _derive_bits(key: str, length: int) -> str:
    """由密钥派生确定性比特序列。"""
    out: list[str] = []
    counter = 0
    while len(out) < length:
        digest = hashlib.sha256(f"{key}|{counter}".encode("utf-8")).digest()
        for byte in digest:
            out.extend(format(byte, "08b"))
        counter += 1
    return "".join(out[:length])


def _watermark_id(key: str) -> str:
    return hashlib.sha256(f"wm|{key}".encode("utf-8")).hexdigest()[:16]


class TextWatermarkProvider:
    """文本统计水印提供器。"""

    def __init__(self, key: str = "senta-default", bits: int = 32,
                 min_confidence: float = 0.9) -> None:
        self.key = key
        self.bits = bits
        self.min_confidence = min_confidence

    # ---------- 嵌入 ----------

    def embed(self, text: str) -> str:
        """嵌入水印：头部比特段 + 锚点冗余（返回带零宽字符的文本）。"""
        if not text:
            return text
        bits = _derive_bits(self.key, self.bits)
        header = self._encode_bits(bits)
        anchors = list(_ANCHOR_RE.finditer(text))
        if not anchors:
            return header + text
        out: list[str] = []
        cursor = 0
        for index, match in enumerate(anchors):
            out.append(text[cursor:match.end()])
            out.append(self._encode_bit(bits[index % len(bits)]))
            cursor = match.end()
        out.append(text[cursor:])
        return header + "".join(out)

    def _encode_bits(self, bits: str) -> str:
        return "".join(self._encode_bit(b) for b in bits)

    @staticmethod
    def _encode_bit(bit: str) -> str:
        char = _BIT_ONE if bit == "1" else _BIT_ZERO
        return char + _VARIATION

    # ---------- 检测 ----------

    def detect(self, text: str) -> WatermarkDetection:
        """检测水印并给出置信度。"""
        if not text:
            return WatermarkDetection(found=False, confidence=0.0, notes=["空文本"])
        extracted = self._extract(text)
        if not extracted:
            return WatermarkDetection(
                found=False, confidence=0.0,
                notes=["未发现零宽水印序列"],
            )
        expected = _derive_bits(self.key, self.bits)
        compare_len = min(len(extracted), len(expected))
        matched = sum(1 for i in range(compare_len) if extracted[i] == expected[i])
        # 分母固定为期望长度：锚点冗余位是附加信息，不应拉低置信度
        total = len(expected)
        confidence = matched / total if total else 0.0
        found = confidence >= self.min_confidence
        notes: list[str] = []
        if 0 < confidence < self.min_confidence:
            notes.append("水印置信度低于阈值（内容可能被改写或裁剪）")
        if len(extracted) != len(expected):
            notes.append("水印长度与预期不一致")
        return WatermarkDetection(
            found=found,
            confidence=confidence,
            watermark_id=_watermark_id(self.key),
            low_confidence=0 < confidence < self.min_confidence,
            bits_matched=matched,
            bits_total=total,
            notes=notes,
        )

    @staticmethod
    def _extract(text: str) -> str:
        """提取零宽比特序列（变体选择符不承载比特，仅作冗余）。"""
        return "".join(
            "1" if ch == _BIT_ONE else "0"
            for ch in text if ch in _ZERO_WIDTH_CHARS
        )

    def watermark_id(self) -> str:
        return _watermark_id(self.key)
