"""Senta 来源证明（SDA-PRV-001，1.0.16 Commercial-Ready Framework Baseline）。

三层：
- 统计水印（TextWatermarkProvider）：低置信度允许但如实标注；
- 签名信封（OutputAttestation + AttestationSigner + AttestationVerifier）：
  内容哈希/版本/决策 ID/模型链/证据哈希/时间/locale/key_id；
- 内容凭证（ContentCredentialProvider + C2PA 适配器）：协议预留，默认 unsupported。

四类来源标签：SentaGenerated / SentaAssisted / SentaEdited / SentaDecisionRecord。
"""

from senta.provenance.attestation import (
    AttestationSigner,
    AttestationVerifier,
    OutputAttestation,
    VerificationResult,
    sha256_hex,
)
from senta.provenance.credential import (
    C2PAAdapter,
    ContentCredentialProvider,
    CredentialResult,
    CredentialStatus,
    NullContentCredentialProvider,
)
from senta.provenance.labels import (
    ALL_LABELS,
    LABEL_MESSAGE_KEYS,
    ProvenanceLabel,
    label_from_text,
)
from senta.provenance.service import ProvenanceBundle, ProvenanceService
from senta.provenance.watermark import TextWatermarkProvider, WatermarkDetection

__all__ = [
    "ALL_LABELS", "AttestationSigner", "AttestationVerifier", "C2PAAdapter",
    "ContentCredentialProvider", "CredentialResult", "CredentialStatus",
    "LABEL_MESSAGE_KEYS", "NullContentCredentialProvider", "OutputAttestation",
    "ProvenanceBundle", "ProvenanceLabel", "ProvenanceService",
    "TextWatermarkProvider", "VerificationResult", "WatermarkDetection",
    "label_from_text", "sha256_hex",
]
