"""四语言 i18n 测试（SDA-I18N-001，1.0.16）。

覆盖验收口径：四语言齐全（错误/风险等级/决策状态/审批状态/安全拒绝/纠偏/
身份回复/审计标题/设备状态/来源状态）、稳定 error_code + locale message、
Accept-Language 与 X-Locale 显式覆盖、API 错误信封按语言渲染。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.errors import NotFoundError, ValidationError
from senta.core.config import load_config
from senta.i18n import (
    DEFAULT_LOCALE,
    SUPPORTED_LOCALES,
    locale_from_headers,
    parse_accept_language,
    resolve_locale,
    t,
    translate_mapping,
)
from senta.i18n.catalog import CATALOG


# ---------- 语言解析 ----------


def test_supported_locales_are_four():
    assert SUPPORTED_LOCALES == ("zh-CN", "zh-TW", "en", "ja-JP")
    assert DEFAULT_LOCALE == "zh-CN"


@pytest.mark.parametrize("header,expected", [
    ("zh-CN,zh;q=0.9", "zh-CN"),
    ("zh-TW,zh;q=0.9", "zh-TW"),
    ("en-US,en;q=0.9", "en"),
    ("ja", "ja-JP"),
    ("fr-FR,fr;q=0.9", None),            # 不支持 → None（调用方回落默认）
    ("", None),
    ("en;q=0.3,ja;q=0.9", "ja-JP"),      # q 值权重优先
])
def test_parse_accept_language(header, expected):
    assert parse_accept_language(header) == expected


def test_resolve_locale_priority():
    # 显式覆盖最高优先级
    assert resolve_locale(explicit="en", accept_language="ja", default="zh-CN") == "en"
    # 无显式走 Accept-Language
    assert resolve_locale(explicit="", accept_language="ja", default="zh-CN") == "ja-JP"
    # 都没有走默认
    assert resolve_locale(default="en") == "en"
    # 显式不受支持 → 回落默认（不串用协商头）
    assert resolve_locale(explicit="fr", accept_language="ja", default="zh-CN") == "zh-CN"


def test_locale_from_headers():
    headers = {"X-Locale": "ja-JP", "Accept-Language": "en"}
    assert locale_from_headers(headers) == "ja-JP"
    headers = {"Accept-Language": "zh-TW"}
    assert locale_from_headers(headers) == "zh-TW"
    assert locale_from_headers({}) == "zh-CN"


# ---------- 目录完整性与覆盖 ----------


def test_catalog_all_locales_complete():
    for key, messages in CATALOG.items():
        for locale in SUPPORTED_LOCALES:
            assert messages.get(locale), f"{key} 缺少 {locale} 翻译"


@pytest.mark.parametrize("key", [
    "error.validation_error", "error.not_found", "error.permission_denied",
    "error.unauthorized", "error.insufficient_scope", "error.enrollment_state",
    "risk.low", "risk.high", "risk.critical",
    "decision.pending", "decision.approved", "decision.rejected",
    "approval.pending", "approval.approved", "approval.rejected",
    "security.pairing_consumed", "security.pairing_expired", "security.device_revoked",
    "security.cross_tenant", "security.production_dev_key",
    "correction.format", "correction.contradiction", "correction.manual_confirm",
    "identity.self_intro", "identity.multi_model_disclosure",
    "audit.enrollment.approved", "audit.device.revoked",
    "device.online", "device.offline",
    "provenance.senta_generated", "provenance.attestation_valid",
])
def test_key_translates_in_all_locales(key):
    for locale in SUPPORTED_LOCALES:
        text = t(key, locale)
        assert text and text != key, f"{key}[{locale}] 未翻译"


def test_error_code_stable_message_localized():
    # 同一错误对象：code 不变，message 随 locale 变
    exc = ValidationError("请求内容未通过校验", message_key="error.validation_error")
    zh = exc.to_envelope("zh-CN")["error"]
    en = exc.to_envelope("en")["error"]
    ja = exc.to_envelope("ja-JP")["error"]
    assert zh["code"] == en["code"] == ja["code"] == "validation_error"
    assert zh["message"] == "请求内容未通过校验"
    assert en["message"] == "Request failed validation"
    assert ja["message"] == t("error.validation_error", "ja-JP")


def test_legacy_error_without_key_keeps_message():
    exc = NotFoundError("自定义原文")
    assert exc.to_envelope("en")["error"]["message"] == "自定义原文"


def test_parameter_substitution():
    text = t("correction.suggestion", "zh-CN", suggestion="改为枚举值 A")
    assert text == "纠偏建议：改为枚举值 A"
    text = t("identity.multi_model_disclosure", "en", models="gpt,claude")
    assert "gpt,claude" in text


def test_missing_key_returns_key_itself():
    assert t("nope.missing", "zh-CN") == "nope.missing"
    with pytest.raises(KeyError):
        t("nope.missing", "zh-CN", strict=True)


def test_translate_mapping_conventions():
    out = translate_mapping({"_i18n_key": "device.online", "name": "box"}, "en")
    assert out["message"] == "Online"
    assert out["name"] == "box"
    out = translate_mapping({"status": "i18n:device.offline"}, "ja-JP")
    assert out["status"] == t("device.offline", "ja-JP")
    assert translate_mapping([{"a": "i18n:common.yes"}], "zh-TW")[0]["a"] == "是"


# ---------- API 错误信封按语言渲染 ----------


def _client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    return TestClient(create_app(config))


def test_api_error_envelope_localized():
    client = _client()
    # 404 走 not_found 码；message 按请求语言渲染
    resp = client.get("/v1/projects/nonexistent-id",
                      headers={"Accept-Language": "en"})
    assert resp.status_code == 404
    error = resp.json()["error"]
    assert error["code"] == "not_found"
    assert error["message"] == t("error.not_found", "en")


def test_api_error_envelope_explicit_locale_header():
    client = _client()
    resp = client.get("/v1/projects/nonexistent-id",
                      headers={"X-Locale": "ja-JP"})
    assert resp.status_code == 404
    assert resp.json()["error"]["message"] == t("error.not_found", "ja-JP")


def test_api_error_envelope_default_zh_cn():
    client = _client()
    resp = client.get("/v1/projects/nonexistent-id")
    assert resp.status_code == 404
    assert resp.json()["error"]["message"] == t("error.not_found", "zh-CN")
