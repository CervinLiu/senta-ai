"""来源证明服务（SDA-PRV-001，1.0.16）：水印 + 签名信封 + C2PA 凭证编排。

对外一次调用产出完整来源链：
1. 文本水印（统计水印，低置信度允许但如实标注）；
2. 签名信封（内容哈希/版本/决策 ID/模型链/证据哈希/时间/locale/key_id/标签）；
3. C2PA 凭证（协议预留，默认 unsupported——不伪造能力）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from senta.provenance.attestation import (
    AttestationSigner,
    AttestationVerifier,
    OutputAttestation,
    VerificationResult,
    sha256_hex,
)
from senta.provenance.credential import (
    ContentCredentialProvider,
    NullContentCredentialProvider,
)
from senta.provenance.labels import ProvenanceLabel
from senta.provenance.watermark import TextWatermarkProvider


@dataclass
class ProvenanceBundle:
    """一次生成的完整来源证明包。"""

    content: str
    label: str
    attestation: OutputAttestation
    watermark: dict = field(default_factory=dict)
    credential: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "content": self.content,
            "label": self.label,
            "attestation": self.attestation.to_dict(),
            "watermark": self.watermark,
            "credential": self.credential,
        }


class ProvenanceService:
    """来源证明编排。"""

    def __init__(
        self,
        signer: AttestationSigner | None = None,
        verifier: AttestationVerifier | None = None,
        watermark_provider: TextWatermarkProvider | None = None,
        credential_provider: ContentCredentialProvider | None = None,
        sda_version: str = "1.0.16",
    ) -> None:
        self.signer = signer or AttestationSigner()
        self.verifier = verifier or AttestationVerifier()
        self.watermark = watermark_provider or TextWatermarkProvider()
        self.credential = credential_provider or NullContentCredentialProvider()
        self.sda_version = sda_version
        # 自动登记本签发方公钥
        self.verifier.register_public_key(self.signer.key_id, self.signer.public_pem)

    def attest(
        self,
        content: str,
        *,
        decision_id: str = "",
        model_chain: tuple[str, ...] = (),
        evidence_hash: str = "",
        locale: str = "zh-CN",
        label: str = ProvenanceLabel.SENTA_GENERATED.value,
        embed_watermark: bool = True,
        metadata: dict | None = None,
    ) -> ProvenanceBundle:
        """为一段内容生成来源证明包。"""
        text = self.watermark.embed(content) if embed_watermark else content
        detection = self.watermark.detect(text)
        attestation = self.signer.build(
            text,
            sda_version=self.sda_version,
            decision_id=decision_id,
            model_chain=tuple(model_chain),
            evidence_hash=evidence_hash,
            locale=locale,
            label=label,
            metadata=metadata,
        )
        credential = self.credential.issue(attestation, text)
        return ProvenanceBundle(
            content=text,
            label=label,
            attestation=attestation,
            watermark=detection.to_dict(),
            credential=credential.to_dict(),
        )

    def verify(self, attestation: OutputAttestation | dict,
               content: str | None = None) -> VerificationResult:
        """验签 + 内容哈希核对。"""
        envelope = (attestation if isinstance(attestation, OutputAttestation)
                    else OutputAttestation.from_dict(attestation))
        return self.verifier.verify(envelope, content=content)

    def verify_bundle(self, bundle: ProvenanceBundle) -> VerificationResult:
        return self.verify(bundle.attestation, content=bundle.content)

    @staticmethod
    def content_hash(content: str) -> str:
        return sha256_hex(content)
