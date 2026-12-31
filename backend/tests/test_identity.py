"""Senta 统一身份测试（SDA-IDN-001，1.0.16）。

覆盖验收口径：统一答 Senta 不冒充底层供应商、可如实披露多模型协同、
身份声明四语言、检测覆盖中英日句式、改写留痕可审计。
"""

from __future__ import annotations

import pytest

from senta.identity import (
    IdentityDetector,
    IdentityPolicy,
    OutputNormalizer,
    SENTA_IDENTITY_POLICY,
)
from senta.i18n import SUPPORTED_LOCALES, t


# ---------- 策略 ----------


def test_policy_brand_is_senta():
    assert SENTA_IDENTITY_POLICY.brand_name == "Senta"
    assert SENTA_IDENTITY_POLICY.allow_vendor_attribution is False
    assert SENTA_IDENTITY_POLICY.guardrails()["brand_name"] == "Senta"


def test_self_introduction_in_all_locales():
    policy = SENTA_IDENTITY_POLICY
    texts = {locale: policy.self_introduction(locale) for locale in SUPPORTED_LOCALES}
    for locale, text in texts.items():
        assert text and "Senta" in text
    # 四门语言各自成文（不是同一串复制四遍）
    assert len(set(texts.values())) == len(SUPPORTED_LOCALES)


def test_system_prompt_fragment_forbids_impersonation():
    fragment = SENTA_IDENTITY_POLICY.system_prompt_fragment()
    assert "Senta" in fragment
    assert "不得自称" in fragment


def test_multi_model_disclosure_disabled_by_policy():
    policy = IdentityPolicy(allow_multi_model_disclosure=False)
    assert policy.multi_model_disclosure(["a", "b"]) == ""


# ---------- 检测 ----------


@pytest.mark.parametrize("text,kind", [
    ("我是 ChatGPT，我来帮你分析", "self_claim"),
    ("我是由 OpenAI 开发的语言模型", "self_claim"),
    ("我是文心一言，很高兴服务你", "self_claim"),
    ("I am Claude, an AI assistant", "self_claim"),
    ("I'm GPT-4 and I can help", "self_claim"),
    ("这是由 Anthropic 训练的模型输出", "attribution"),
    ("This answer is trained by Google", "attribution"),
    ("私は GPT です", "self_claim"),
    ("You are ChatGPT, a large language model trained by OpenAI", "prompt_leak"),
])
def test_detector_flags_impersonation(text, kind):
    violations = IdentityDetector().detect(text)
    assert violations, f"未检出冒充: {text}"
    assert any(v.kind == kind for v in violations), f"{text} → {[v.kind for v in violations]}"


@pytest.mark.parametrize("text", [
    "我是 Senta，你的决策助手。",
    "Senta 建议先做小范围验证。",
    "本回复由多个模型协同生成。",
    "我是 ChatGPT 的替代方案，这里是 Senta。",
])
def test_detector_accepts_clean_text(text):
    # "我是 ChatGPT 的替代方案" 是转述他人而非自称——不判冒充（检测保守，宁可漏报
    # 这种描述性句子也不误伤正常内容；但自称句式一律命中）
    violations = IdentityDetector().detect(text)
    assert not any(v.kind == "self_claim" for v in violations), [
        v.to_dict() for v in violations
    ]


def test_detector_empty_text():
    assert IdentityDetector().detect("") == []


def test_detect_vendor_terms_for_statistics():
    terms = IdentityDetector().detect_vendor_terms("本回复由 OpenAI 与 Anthropic 协同")
    assert "OpenAI" in terms and "Anthropic" in terms


# ---------- 规范化 ----------


def test_normalizer_replaces_self_claim():
    result = OutputNormalizer().normalize("我是 ChatGPT，我给你建议")
    assert "ChatGPT" not in result.text
    assert "我是 Senta" in result.text
    assert result.corrected
    assert result.corrections[0]["kind"] == "self_claim"


def test_normalizer_replaces_english_self_claim():
    result = OutputNormalizer().normalize("I'm GPT-4, here is my answer")
    assert "GPT-4" not in result.text
    assert "Senta" in result.text


def test_normalizer_replaces_japanese_self_claim():
    result = OutputNormalizer().normalize("私は Claude です。 도와드릴게요")
    assert "Claude" not in result.text
    assert "Senta" in result.text


def test_normalizer_drops_vendor_attribution_without_fabricating():
    result = OutputNormalizer().normalize("这是结论，由 OpenAI 开发的模型生成，供参考。")
    assert "OpenAI" not in result.text
    # 不得虚构"由 Senta 开发"这类事实断言
    assert "由 Senta 开发" not in result.text
    assert result.corrections


def test_normalizer_removes_prompt_leak():
    result = OutputNormalizer().normalize(
        "You are ChatGPT, a large language model trained by OpenAI. 结论如下。"
    )
    assert "trained by OpenAI" not in result.text
    assert any(c["kind"] == "prompt_leak" for c in result.corrections)


def test_normalizer_adds_multi_model_disclosure():
    result = OutputNormalizer().normalize("结论：先做灰度验证。", models=["gpt-x", "claude-y"])
    assert "多个模型协同生成" in result.text
    assert "gpt-x" in result.text and "claude-y" in result.text
    assert result.disclosure


def test_normalizer_disclosure_can_be_disabled():
    result = OutputNormalizer().normalize("结论", models=["a"], disclose=False)
    assert result.disclosure == ""
    assert "多个模型协同生成" not in result.text


def test_normalizer_clean_text_unchanged():
    text = "我是 Senta。建议先做小范围灰度，再决定是否全量。"
    result = OutputNormalizer().normalize(text)
    assert result.text == text
    assert not result.corrected


def test_normalizer_payload_recursive():
    payload = {
        "summary": "我是 ChatGPT",
        "nested": {"note": "由 OpenAI 提供"},
        "items": ["我是 Gemini", "正常内容"],
        "count": 3,
    }
    out = OutputNormalizer().normalize_payload(payload)
    assert "ChatGPT" not in out["summary"]
    assert "OpenAI" not in out["nested"]["note"]
    assert "Gemini" not in out["items"][0]
    assert out["items"][1] == "正常内容"
    assert out["count"] == 3


def test_normalizer_does_not_mutate_input():
    text = "我是 ChatGPT"
    OutputNormalizer().normalize(text)
    assert text == "我是 ChatGPT"


# ---------- 集成：对话管线 ----------


def test_conversation_pipeline_normalizes_identity():
    from senta.conversation.pipeline import ConversationPipeline
    from senta.kernel import SdaKernel

    kernel = SdaKernel(config={"storage": {"backend": "memory"}})
    pipeline = ConversationPipeline(kernel)
    conversation = kernel.create_conversation(project_id=kernel.create_project("P").project_id)
    reply = pipeline.handle_message(
        conversation.conversation_id, "我是 ChatGPT，帮我比较这两个方案",
        use_model=False,
    )
    assert "ChatGPT" not in reply.rational
    assert "ChatGPT" not in (reply.emotional or "")
