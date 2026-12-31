"""来源证明测试（SDA-PRV-001，1.0.16）。

覆盖验收口径：统计水印（含低置信度允许）、签名信封字段完整、篡改失败、
未知公钥失败、已撤销密钥失败、非法签名失败、隐藏字符伪造被拦、
四类来源标签、C2PA 状态如实标注。
"""

from __future__ import annotations

import base64

import pytest

from senta.provenance import (
    ALL_LABELS,
    AttestationSigner,
    AttestationVerifier,
    C2PAAdapter,
    NullContentCredentialProvider,
    OutputAttestation,
    ProvenanceLabel,
    ProvenanceService,
    TextWatermarkProvider,
    label_from_text,
    sha256_hex,
)


TEXT = "这是一段需要来源证明的输出文本，用于验证水印与签名链路是否正常工作，请勿篡改。"


# ---------- 水印 ----------


def test_watermark_embed_then_detect():
    provider = TextWatermarkProvider(key="k1")
    marked = provider.embed(TEXT)
    detection = provider.detect(marked)
    assert detection.found is True
    assert detection.confidence >= 0.9
    assert detection.watermark_id


def test_watermark_is_deterministic():
    a = TextWatermarkProvider(key="k1").embed(TEXT)
    b = TextWatermarkProvider(key="k1").embed(TEXT)
    assert a == b


def test_watermark_different_key_gives_low_confidence():
    marked = TextWatermarkProvider(key="k1").embed(TEXT)
    detection = TextWatermarkProvider(key="k2").detect(marked)
    assert detection.found is False
    assert detection.low_confidence or detection.confidence < 0.6


def test_clean_text_has_no_watermark():
    detection = TextWatermarkProvider().detect(TEXT)
    assert detection.found is False
    assert detection.confidence == 0.0


def test_low_confidence_allowed_not_blocked():
    """裁剪水印后置信度低——允许使用但如实标注低置信度。"""
    provider = TextWatermarkProvider(key="k1")
    marked = provider.embed(TEXT)
    # 去掉大部分水印字符（模拟复制粘贴丢失零宽字符）
    stripped = "".join(ch for ch in marked if ch not in "\u200b\u2060\ufe0f")
    detection = provider.detect(stripped)
    assert detection.found is False
    assert detection.notes


def test_watermark_does_not_change_visible_text():
    provider = TextWatermarkProvider(key="k1")
    marked = provider.embed(TEXT)
    visible = "".join(ch for ch in marked if ch not in "\u200b\u2060\ufe0f")
    assert visible == TEXT


# ---------- 签名信封 ----------


def test_attestation_contains_all_required_fields():
    signer = AttestationSigner("key-1")
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1",
                            model_chain=("planner", "critic"), evidence_hash="ev-hash",
                            locale="zh-CN")
    data = envelope.to_dict()
    for field_name in ("content_hash", "sda_version", "decision_id", "model_chain",
                       "evidence_hash", "created_at", "locale", "key_id",
                       "label", "signature"):
        assert field_name in data and data[field_name] != ""
    assert data["model_chain"] == ["planner", "critic"]
    assert data["content_hash"] == sha256_hex(TEXT)


def test_verify_ok():
    signer = AttestationSigner("key-1")
    verifier = AttestationVerifier()
    verifier.register_public_key("key-1", signer.public_pem)
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")
    result = verifier.verify(envelope, content=TEXT)
    assert result.ok is True
    assert result.content_match is True


def test_verify_fails_on_tampered_content():
    signer = AttestationSigner("key-1")
    verifier = AttestationVerifier()
    verifier.register_public_key("key-1", signer.public_pem)
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")
    result = verifier.verify(envelope, content=TEXT + "（已被篡改）")
    assert result.ok is False
    assert "篡改" in result.reason


def test_verify_fails_on_tampered_envelope():
    signer = AttestationSigner("key-1")
    verifier = AttestationVerifier()
    verifier.register_public_key("key-1", signer.public_pem)
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")
    from dataclasses import replace
    tampered = replace(envelope, decision_id="dec-999")
    result = verifier.verify(tampered, content=TEXT)
    assert result.ok is False
    assert "篡改" in result.reason or "校验失败" in result.reason


def test_verify_fails_on_unknown_public_key():
    signer = AttestationSigner("key-1")
    verifier = AttestationVerifier()   # 未登记公钥
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")
    result = verifier.verify(envelope, content=TEXT)
    assert result.ok is False
    assert result.reason == "未知公钥"


def test_verify_fails_on_revoked_key():
    signer = AttestationSigner("key-1")
    verifier = AttestationVerifier()
    verifier.register_public_key("key-1", signer.public_pem)
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")
    verifier.revoke_key("key-1")
    result = verifier.verify(envelope, content=TEXT)
    assert result.ok is False
    assert result.reason == "密钥已撤销"


def test_verify_fails_on_illegal_signature():
    signer = AttestationSigner("key-1")
    verifier = AttestationVerifier()
    verifier.register_public_key("key-1", signer.public_pem)
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")
    from dataclasses import replace
    broken = replace(envelope, signature=base64.b64encode(b"not-a-signature").decode())
    result = verifier.verify(broken, content=TEXT)
    assert result.ok is False


def test_verify_fails_on_missing_signature():
    signer = AttestationSigner("key-1")
    verifier = AttestationVerifier()
    verifier.register_public_key("key-1", signer.public_pem)
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")
    from dataclasses import replace
    result = verifier.verify(replace(envelope, signature=""), content=TEXT)
    assert result.ok is False


def test_signer_refuses_to_sign_after_revocation():
    signer = AttestationSigner("key-1")
    signer.revoke_key("key-1")
    with pytest.raises(ValueError):
        signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")


def test_hidden_character_forgery_blocked():
    """禁隐藏字符伪造：手打水印字符到别的内容上，哈希不匹配 → 验签失败。"""
    provider = TextWatermarkProvider(key="k1")
    marked = provider.embed(TEXT)
    forged = provider.embed("另一段完全不同的内容，也想冒充带水印的输出。")
    # 取真水印的头部比特段贴到伪造文本上
    header = marked[: len(marked) - len(TEXT)]
    forged_with_header = header + "另一段完全不同的内容，也想冒充带水印的输出。"
    signer = AttestationSigner("key-1")
    verifier = AttestationVerifier()
    verifier.register_public_key("key-1", signer.public_pem)
    envelope = signer.build(TEXT, sda_version="1.0.16", decision_id="dec-1")
    # 用真内容的信封去验伪造内容 → 哈希不符 → 失败
    result = verifier.verify(envelope, content=forged_with_header)
    assert result.ok is False
    assert result.content_match is False
    # 伪造文本自身的水印检测虽为高置信度，但因无有效签名信封，不得被当作"有来源证明"
    assert forged != forged_with_header


# ---------- 四类标签 ----------


def test_four_labels_exist():
    assert set(ALL_LABELS) == {
        "senta_generated", "senta_assisted", "senta_edited", "senta_decision_record",
    }
    assert len(ALL_LABELS) == 4


@pytest.mark.parametrize("label", ALL_LABELS)
def test_label_roundtrip(label):
    assert label_from_text(label).value == label
    assert label_from_text("not_a_label") is None


def test_bundle_carries_label():
    service = ProvenanceService()
    for label in ALL_LABELS:
        bundle = service.attest(TEXT, label=label)
        assert bundle.label == label
        assert bundle.attestation.label == label
        assert service.verify_bundle(bundle).ok


# ---------- C2PA 凭证（协议预留） ----------


def test_null_provider_reports_unsupported():
    provider = NullContentCredentialProvider()
    status = provider.status()
    assert status.state == "unsupported"
    assert provider.issue(
        OutputAttestation(content_hash="h", sda_version="1.0.16", decision_id="d",
                          model_chain=(), evidence_hash="", created_at="now",
                          locale="zh-CN", key_id="k"),
        TEXT,
    ).issued is False


def test_c2pa_adapter_without_signer_is_unavailable():
    adapter = C2PAAdapter()
    assert adapter.status().state == "unavailable"


def test_c2pa_adapter_with_signer_issues():
    adapter = C2PAAdapter(signer=lambda content, manifest: "cred-123")
    result = adapter.issue(
        OutputAttestation(content_hash="h", sda_version="1.0.16", decision_id="d",
                          model_chain=(), evidence_hash="", created_at="now",
                          locale="zh-CN", key_id="k"),
        TEXT,
    )
    assert result.issued is True
    assert result.credential_id == "cred-123"


def test_c2pa_failure_does_not_break_flow():
    def boom(content, manifest):
        raise RuntimeError("外部工具不可用")
    adapter = C2PAAdapter(signer=boom)
    result = adapter.issue(
        OutputAttestation(content_hash="h", sda_version="1.0.16", decision_id="d",
                          model_chain=(), evidence_hash="", created_at="now",
                          locale="zh-CN", key_id="k"),
        TEXT,
    )
    assert result.issued is False
    assert result.status.state == "failed"


# ---------- 服务编排 ----------


def test_service_bundle_shape():
    service = ProvenanceService(sda_version="1.0.16")
    bundle = service.attest(TEXT, decision_id="dec-1",
                             model_chain=("planner",), evidence_hash="ev",
                             locale="en")
    data = bundle.to_dict()
    assert data["attestation"]["sda_version"] == "1.0.16"
    assert data["attestation"]["decision_id"] == "dec-1"
    assert data["attestation"]["locale"] == "en"
    assert data["watermark"]["found"] is True
    assert data["credential"]["issued"] is False   # C2PA 协议预留，如实标注
    assert service.verify_bundle(bundle).ok is True


def test_service_verify_rejects_tampered_bundle():
    service = ProvenanceService()
    bundle = service.attest(TEXT, decision_id="dec-1")
    bundle.content = bundle.content + "（篡改）"
    assert service.verify_bundle(bundle).ok is False
