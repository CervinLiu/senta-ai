"""来源签名信封（SDA-PRV-001，1.0.16）：内容哈希 + 元数据 + Ed25519 签名。

信封字段（缺一不可）：
- content_hash   内容哈希（sha256，覆盖含零宽字符原文——禁隐藏字符伪造）
- sda_version    SDA 版本
- decision_id    决策 ID
- model_chain    模型链类别（模型角色/类型，不是厂商名——身份归 Senda，链条透明）
- evidence_hash  证据哈希
- created_at     生成时间（ISO8601 UTC）
- locale         生成语言
- key_id         签名密钥 ID
- label          四类来源标签
- signature      base64 签名（对信封规范化 JSON 签名）

验证失败四类：内容被篡改 / 未知公钥 / 密钥已撤销 / 签名非法。
"""

from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from senta.provenance.labels import ProvenanceLabel, label_from_text


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical(payload: dict) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


@dataclass(frozen=True)
class OutputAttestation:
    """来源证明信封。"""

    content_hash: str
    sda_version: str
    decision_id: str
    model_chain: tuple[str, ...]
    evidence_hash: str
    created_at: str
    locale: str
    key_id: str
    label: str = ProvenanceLabel.SENTA_GENERATED.value
    algorithm: str = "ed25519"
    signature: str = ""
    metadata: dict = field(default_factory=dict)

    def signing_payload(self) -> dict:
        """待签名字段（不含 signature 本身）。"""
        return {
            "content_hash": self.content_hash,
            "sda_version": self.sda_version,
            "decision_id": self.decision_id,
            "model_chain": list(self.model_chain),
            "evidence_hash": self.evidence_hash,
            "created_at": self.created_at,
            "locale": self.locale,
            "key_id": self.key_id,
            "label": self.label,
            "algorithm": self.algorithm,
            "metadata": self.metadata,
        }

    def to_dict(self) -> dict:
        data = self.signing_payload()
        data["signature"] = self.signature
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "OutputAttestation":
        return cls(
            content_hash=data.get("content_hash", ""),
            sda_version=data.get("sda_version", ""),
            decision_id=data.get("decision_id", ""),
            model_chain=tuple(data.get("model_chain") or ()),
            evidence_hash=data.get("evidence_hash", ""),
            created_at=data.get("created_at", ""),
            locale=data.get("locale", "zh-CN"),
            key_id=data.get("key_id", ""),
            label=data.get("label", ProvenanceLabel.SENTA_GENERATED.value),
            algorithm=data.get("algorithm", "ed25519"),
            signature=data.get("signature", ""),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class VerificationResult:
    """验签结论。"""

    ok: bool
    reason: str = ""
    key_id: str = ""
    content_match: bool = False

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "reason": self.reason,
            "key_id": self.key_id,
            "content_match": self.content_match,
        }


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class AttestationSigner:
    """签发方：管理密钥、签发信封、撤销密钥。"""

    def __init__(self, key_id: str = "senta-attest-1") -> None:
        self.key_id = key_id
        self._private = Ed25519PrivateKey.generate()
        self._revoked: set[str] = set()

    @property
    def public_pem(self) -> str:
        return self._private.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        ).decode("ascii")

    def revoke_key(self, key_id: str | None = None) -> None:
        self._revoked.add(key_id or self.key_id)

    def is_revoked(self, key_id: str) -> bool:
        return key_id in self._revoked

    def sign(self, attestation: OutputAttestation) -> OutputAttestation:
        """对信封签名（签名覆盖除 signature 外的全部字段）。"""
        if self.is_revoked(self.key_id):
            raise ValueError("签名密钥已撤销，不得签发")
        payload = _canonical(attestation.signing_payload())
        sig = self._private.sign(payload)
        return replace(attestation, key_id=self.key_id,
                       signature=base64.b64encode(sig).decode("ascii"))

    def build(self, content: str, *, sda_version: str, decision_id: str,
              model_chain: tuple[str, ...] = (), evidence_hash: str = "",
              locale: str = "zh-CN",
              label: str = ProvenanceLabel.SENTA_GENERATED.value,
              metadata: dict | None = None) -> OutputAttestation:
        """构造并签名一个信封。"""
        attestation = OutputAttestation(
            content_hash=sha256_hex(content),
            sda_version=sda_version,
            decision_id=decision_id,
            model_chain=tuple(model_chain),
            evidence_hash=evidence_hash,
            created_at=utc_now_iso(),
            locale=locale,
            key_id=self.key_id,
            label=label,
            metadata=dict(metadata or {}),
        )
        return self.sign(attestation)


class AttestationVerifier:
    """验证方：登记公钥、撤销密钥、验签。"""

    def __init__(self) -> None:
        self._public_keys: dict[str, Ed25519PublicKey] = {}
        self._revoked: set[str] = set()

    def register_public_key(self, key_id: str, pem: str) -> None:
        public = serialization.load_pem_public_key(pem.encode("ascii"))
        self._public_keys[key_id] = public

    def revoke_key(self, key_id: str) -> None:
        self._revoked.add(key_id)

    def verify(self, attestation: OutputAttestation, content: str | None = None) -> VerificationResult:
        """验签：签名有效 + 内容哈希匹配才算通过。"""
        key_id = attestation.key_id
        if key_id in self._revoked:
            return VerificationResult(False, "密钥已撤销", key_id)
        public = self._public_keys.get(key_id)
        if public is None:
            return VerificationResult(False, "未知公钥", key_id)
        if not attestation.signature:
            return VerificationResult(False, "缺少签名", key_id)
        content_match = True
        if content is not None:
            content_match = sha256_hex(content) == attestation.content_hash
            if not content_match:
                return VerificationResult(False, "内容哈希不匹配（内容被篡改）", key_id,
                                          content_match=False)
        try:
            sig = base64.b64decode(attestation.signature)
        except Exception:
            return VerificationResult(False, "签名编码非法", key_id)
        try:
            public.verify(sig, _canonical(attestation.signing_payload()))
        except InvalidSignature:
            return VerificationResult(False, "签名校验失败（信封被篡改）", key_id,
                                      content_match=content_match)
        except Exception:
            return VerificationResult(False, "签名非法", key_id)
        if label_from_text(attestation.label) is None:
            return VerificationResult(False, "来源标签非法", key_id, content_match=content_match)
        return VerificationResult(True, "验证通过", key_id, content_match=content_match)
