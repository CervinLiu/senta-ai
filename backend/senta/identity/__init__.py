"""Senta 统一身份（SDA-IDN-001，1.0.16 Commercial-Ready Framework Baseline）。

对外只有一个身份：Senta。不冒充底层模型供应商；多模型协同时如实披露。
- policy：身份策略与文案（不可变策略对象）；
- detector：冒充表述检测（只标记不改写）；
- normalizer：改写为统一身份 + 可选多模型披露（改写留痕）。
"""

from senta.identity.detector import IdentityDetector, IdentityViolation
from senta.identity.normalizer import NormalizationResult, OutputNormalizer
from senta.identity.policy import BRAND_NAME, SENTA_IDENTITY_POLICY, IdentityPolicy

__all__ = [
    "BRAND_NAME", "IdentityDetector", "IdentityPolicy", "IdentityViolation",
    "NormalizationResult", "OutputNormalizer", "SENTA_IDENTITY_POLICY",
]
