"""云端语音双供应商测试（SDA-VOICE-002，2.0.0）：豆包 + Gemini 适配层。

覆盖（对齐 03-技术研发方案 §6.6 Mock 测试策略）：
- 传输层：httpx.MockTransport 注入假响应（成功结构化 / schema 不符 / 超时 / 401）；
- 签名层：V4 风格签名确定性（同时辰同载荷同签名、异时辰异签名、密钥不入
  Credential 段）；
- 降级语义：任何失败 → segments=[{"degrade_reason": ...}]，绝不抛错、绝不空串；
- 区域→供应商映射：mainland_cn/hong_kong_macau_tw → doubao，oversea → gemini，
  unknown → 本地降级并带区域原因；密钥缺失 → 通道不注册；
- 诚实口径：本文件全部走 Mock，无真实供应商联调数据。
"""

from __future__ import annotations

import hashlib
import json

import httpx
import pytest

from senta.core.config import load_config
from senta.voice.cloud import (
    DoubaoVoiceProvider,
    GeminiVoiceProvider,
    _v4_signature,
)
from senta.voice.router import ChannelConfig, VoiceRouter

AUDIO = b"\x00\x01" * 64

# 豆包假响应：submit 成功；query 首次处理中、二次完成
_DOUBAO_UTTERANCES = [
    {
        "definite": True,
        "start_time": 0,
        "end_time": 1500,
        "text": "今天开会讨论预算",
        "words": [
            {"text": "今天", "start_time": 0, "end_time": 400, "confidence": 0.95},
            {"text": "开会", "start_time": 400, "end_time": 900, "confidence": 0.92},
        ],
    },
    {
        "definite": True,
        "start_time": 1600,
        "end_time": 2600,
        "text": "场地费另算",
        "words": [
            {"text": "场地费", "start_time": 1600, "end_time": 2100, "confidence": 0.88},
            {"text": "另算", "start_time": 2100, "end_time": 2600, "confidence": 0.90},
        ],
    },
]


def _doubao_handler_factory(*, submit_code: int = 0, query_states: list[dict] | None = None):
    """按 URL 分派：/api/v1/auc 提交，/api/v1/auc/query 轮询（按序消费）。"""
    states = list(query_states or [
        {"code": 2000, "message": "processing"},
        {"code": 0, "data": {"result": _DOUBAO_UTTERANCES,
                             "audio_info": {"duration": 2600}}},
    ])
    calls = {"submit": 0, "query": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/auc":
            calls["submit"] += 1
            body = {"code": submit_code, "message": "success" if submit_code == 0
                    else "auth failed"}
            return httpx.Response(401 if submit_code else 200, json=body)
        if request.url.path == "/api/v1/auc/query":
            calls["query"] += 1
            state = states[min(calls["query"] - 1, len(states) - 1)]
            return httpx.Response(200, json=state)
        raise AssertionError(f"未预期路径: {request.url.path}")

    return handler, calls


def _doubao_provider(**kwargs) -> DoubaoVoiceProvider:
    handler, calls = _doubao_handler_factory(**kwargs)
    provider = DoubaoVoiceProvider(
        app_id="test-app", access_token="test-token-1234567890",
        transport=httpx.MockTransport(handler),
        max_polls=5, poll_interval=0.0, sleeper=lambda _: None,
    )
    provider._calls = calls  # type: ignore[attr-defined]
    return provider


# ---------- 豆包：成功路径 ----------

def test_doubao_transcribe_success_parses_segments():
    provider = _doubao_provider()
    result = provider.transcribe(AUDIO, language="zh")
    assert result.provider == "doubao" and result.channel == "cloud"
    assert result.text == "今天开会讨论预算场地费另算"
    assert result.language == "zh"
    assert len(result.segments) == 2
    assert result.segments[0]["start"] == 0.0
    assert result.segments[0]["end"] == pytest.approx(1.5)
    assert result.segments[1]["text"] == "场地费另算"
    assert result.segments[0]["words"][0]["text"] == "今天"
    assert result.segments[0]["words"][0]["start"] == 0.0
    # 置信度 = 各段正置信度均值（(0.95+0.92+0.88+0.90)/4 = 0.9125）
    assert result.confidence == pytest.approx(0.9125, abs=0.0001)
    # 无降级标记
    assert all("degrade_reason" not in s for s in result.segments)
    # 提交一次 + 轮询两次（首次 processing）
    assert provider._calls["submit"] == 1  # type: ignore[attr-defined]
    assert provider._calls["query"] == 2  # type: ignore[attr-defined]


def test_doubao_submit_failure_degrades_with_code():
    provider = _doubao_provider(submit_code=45000000)
    result = provider.transcribe(AUDIO, language="zh")
    assert result.text == "" and result.confidence == 0.0
    assert result.provider == "doubao" and result.channel == "cloud"
    assert "degrade_reason" in result.segments[0]
    assert "45000000" in result.segments[0]["degrade_reason"]


def test_doubao_timeout_degrades_never_raises():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("read timeout", request=request)

    provider = DoubaoVoiceProvider(
        app_id="a", access_token="t", transport=httpx.MockTransport(handler))
    result = provider.transcribe(AUDIO, language="zh")
    assert result.text == ""
    assert "TimeoutException" in result.segments[0]["degrade_reason"]


def test_doubao_poll_exhaustion_degrades():
    provider = _doubao_provider(query_states=[{"code": 2000, "message": "processing"}])
    result = provider.transcribe(AUDIO, language="zh")
    assert "轮询超时" in result.segments[0]["degrade_reason"]


def test_doubao_terminal_query_error_degrades():
    provider = _doubao_provider(query_states=[{"code": 45000002, "message": "bad audio"}])
    result = provider.transcribe(AUDIO)
    assert "45000002" in result.segments[0]["degrade_reason"]


# ---------- 豆包：签名 ----------

def test_v4_signature_deterministic_and_sensitive_free():
    headers = {"X-Api-App-Key": "app-1", "X-Api-Access-Key": "token-abcdef",
               "X-Api-Request-Id": "req-1"}
    kwargs = dict(method="POST", path="/api/v1/auc", query="", headers=headers,
                  payload_hash=hashlib.sha256(b"body").hexdigest(),
                  timestamp="1755000000", secret="token-abcdef",
                  service="openspeech", credential_id="app-1")
    sig_a = _v4_signature(**kwargs)
    sig_b = _v4_signature(**kwargs)
    assert sig_a == sig_b  # 同时辰同载荷 → 同签名（确定性）
    sig_c = _v4_signature(**{**kwargs, "timestamp": "1755000001"})
    assert sig_c != sig_a  # 异时辰 → 异签名
    assert sig_a.startswith("HMAC-SHA256 Credential=app-1/")
    assert "SignedHeaders=" in sig_a
    # 密钥本体不进 Authorization 明文段
    assert "token-abcdef" not in sig_a.split("Signature=")[0]


def test_doubao_signed_headers_sent():
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(request.headers)
        return httpx.Response(200, json={"code": 0, "data": {"result": []}})

    provider = DoubaoVoiceProvider(
        app_id="app-1", access_token="token-abcdef",
        transport=httpx.MockTransport(handler),
        max_polls=1, poll_interval=0.0, sleeper=lambda _: None)
    result = provider.transcribe(AUDIO, language="zh")
    assert result.text == ""  # 空 result → 空转写（非降级）
    assert seen["x-api-app-key"] == "app-1"
    assert seen["x-api-access-key"] == "token-abcdef"
    assert seen["x-api-resource-id"] == "volc.bigasr.auc"
    assert seen["authorization"].startswith("HMAC-SHA256 ")


# ---------- Gemini ----------

def _gemini_response(parts: list[dict], *, block_reason: str = "") -> dict:
    response: dict = {"candidates": [{"content": {"role": "model", "parts": parts}}]}
    if block_reason:
        response["promptFeedback"] = {"blockReason": block_reason}
    return response


def _gemini_provider(handler) -> GeminiVoiceProvider:
    return GeminiVoiceProvider(api_key="gm-key-1234567890",
                               transport=httpx.MockTransport(handler))


def test_gemini_transcribe_success_validates_schema():
    payload = {
        "segments": [
            {"start": 0.0, "end": 1.2, "text": "你好世界", "speaker": "S1",
             "confidence": 0.93, "words": []},
            {"start": 1.3, "end": 2.0, "text": "hello", "confidence": 0.88,
             "words": []},
        ],
        "language": "zh-en",
    }

    def handler(request: httpx.Request) -> httpx.Response:
        # 密钥走 header 不进 URL（防异常消息外泄）
        assert request.headers["x-goog-api-key"] == "gm-key-1234567890"
        assert "key=" not in str(request.url)
        return httpx.Response(200, json=_gemini_response([{"text": json.dumps(payload)}]))

    result = _gemini_provider(handler).transcribe(AUDIO, language="zh-en")
    assert result.provider == "gemini" and result.channel == "cloud"
    assert result.text == "你好世界hello"
    assert result.language == "zh-en"  # 结构化输出优先于入参
    assert result.confidence == pytest.approx(0.905, abs=0.0001)
    assert result.segments[0]["speaker"] == "S1"


def test_gemini_schema_mismatch_degrades():
    def handler(request: httpx.Request) -> httpx.Response:
        # segments 是字符串：SpeechAnalysisResult 校验失败
        return httpx.Response(200, json=_gemini_response(
            [{"text": json.dumps({"segments": "not-a-list", "language": "zh"})}]))

    result = _gemini_provider(handler).transcribe(AUDIO)
    assert result.text == "" and result.confidence == 0.0
    assert "校验失败" in result.segments[0]["degrade_reason"]


def test_gemini_non_json_output_degrades():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_gemini_response([{"text": "plain text"}]))

    result = _gemini_provider(handler).transcribe(AUDIO)
    assert "校验失败" in result.segments[0]["degrade_reason"]


def test_gemini_timeout_degrades():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("read timeout", request=request)

    result = _gemini_provider(handler).transcribe(AUDIO)
    assert "TimeoutException" in result.segments[0]["degrade_reason"]


def test_gemini_401_degrades():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"code": 401,
                                                   "message": "invalid key"}})

    result = _gemini_provider(handler).transcribe(AUDIO)
    assert result.text == ""
    assert "degrade_reason" in result.segments[0]
    # 401 消息不得含密钥（密钥只走 header，URL 无查询串）
    assert "gm-key" not in result.segments[0]["degrade_reason"]


def test_gemini_safety_block_degrades():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_gemini_response(
            [{"text": "{}"}], block_reason="SAFETY"))

    result = _gemini_provider(handler).transcribe(AUDIO)
    assert "SAFETY" in result.segments[0]["degrade_reason"]


def test_gemini_empty_candidates_degrades():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": []})

    result = _gemini_provider(handler).transcribe(AUDIO)
    assert "校验失败" in result.segments[0]["degrade_reason"]


# ---------- 区域 → 供应商映射 ----------

def _router_with_two_clouds() -> VoiceRouter:
    router = VoiceRouter()
    router.register(ChannelConfig(
        name="local-faster-whisper", kind="local",
        provider=_StubProvider(), languages=("zh", "en")))
    router.register(ChannelConfig(
        name="cloud-doubao", kind="cloud", provider=_StubProvider(),
        languages=("zh", "en"), supports_fuzzy=True, supports_proper_nouns=True,
        supports_mixed=True, regions=("mainland_cn", "hong_kong_macau_tw")))
    router.register(ChannelConfig(
        name="cloud-gemini", kind="cloud", provider=_StubProvider(),
        languages=("zh", "en"), supports_fuzzy=True, supports_proper_nouns=True,
        supports_mixed=True, regions=("oversea",)))
    return router


class _StubProvider:
    name = "stub"
    channel = "cloud"

    def transcribe(self, audio: bytes, language: str = ""):
        raise AssertionError("路由测试不应触发真实转写")


def test_region_maps_to_matching_cloud_provider():
    router = _router_with_two_clouds()
    # 本地满足基础语言：本地优先（与 1.0.17 语义一致）
    assert router.route("zh").channel.name == "local-faster-whisper"
    assert router.route("zh", region="oversea").channel.name == "local-faster-whisper"
    # 质量信号升云端 + 区域过滤
    d = router.route("zh", mixed=True, region="mainland_cn")
    assert d.channel.name == "cloud-doubao" and d.fallback_used
    d = router.route("zh", mixed=True, region="hong_kong_macau_tw")
    assert d.channel.name == "cloud-doubao"
    d = router.route("zh", mixed=True, region="oversea")
    assert d.channel.name == "cloud-gemini"


def test_region_unknown_degrades_to_local_with_reason():
    router = _router_with_two_clouds()
    d = router.route("zh", mixed=True, region="unknown")
    assert d.channel.name == "local-faster-whisper" and d.fallback_used
    assert "区域 unknown 无匹配云供应商" in d.reason


def test_region_empty_keeps_registry_order():
    """region 为空 = 不过滤：按注册序选首个满足质量信号的云端（向后兼容）。"""
    router = _router_with_two_clouds()
    d = router.route("zh", mixed=True)
    assert d.channel.name == "cloud-doubao"
    assert "区域" not in d.reason


def test_no_cloud_at_all_degrades_explicitly():
    router = VoiceRouter([ChannelConfig(name="local", kind="local",
                                        provider=_StubProvider())])
    d = router.route("fr", region="oversea")
    assert d.channel.name == "local" and d.fallback_used
    assert "区域 oversea 无匹配云供应商" in d.reason


# ---------- 应用装配与配置注入 ----------

def _voice_config(*, cloud_enabled: bool, keys: bool) -> dict:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["isolation"]["voice"] = {
        "local_enabled": True,
        "cloud_enabled": cloud_enabled,
        "providers": {
            "doubao": {"app_id": "app-x" if keys else "",
                       "access_token": "tok-x" if keys else ""},
            "gemini": {"api_key": "gm-x" if keys else ""},
        },
    }
    return config


def _channel_names(client) -> list[str]:
    from fastapi.testclient import TestClient  # noqa: F401（类型提示用）
    return [c.name for c in client.app.state.voice_router._channels]


def test_app_registers_regional_cloud_channels_with_keys():
    from fastapi.testclient import TestClient

    from senta.api.app import create_app

    with TestClient(create_app(_voice_config(cloud_enabled=True, keys=True))) as client:
        names = _channel_names(client)
        assert "cloud-doubao" in names and "cloud-gemini" in names
        assert "cloud-gateway" in names  # 中立骨架兜底
        router = client.app.state.voice_router
        assert router.route("zh", mixed=True,
                            region="mainland_cn").channel.name == "cloud-doubao"
        assert router.route("zh", mixed=True,
                            region="oversea").channel.name == "cloud-gemini"


def test_app_skips_cloud_channels_without_keys():
    from fastapi.testclient import TestClient

    from senta.api.app import create_app

    with TestClient(create_app(_voice_config(cloud_enabled=True, keys=False))) as client:
        names = _channel_names(client)
        assert "cloud-doubao" not in names and "cloud-gemini" not in names
        assert "cloud-gateway" in names  # 密钥无关的中立骨架仍注册


def test_app_no_cloud_channels_when_disabled():
    from fastapi.testclient import TestClient

    from senta.api.app import create_app

    with TestClient(create_app(_voice_config(cloud_enabled=False, keys=True))) as client:
        names = _channel_names(client)
        assert names == ["local-faster-whisper"]


def test_env_vars_inject_voice_provider_secrets(monkeypatch):
    monkeypatch.setenv("SDA_ISOLATION_VOICE_DOUBAO_APP_ID", "env-app")
    monkeypatch.setenv("SDA_ISOLATION_VOICE_DOUBAO_TOKEN", "env-token")
    monkeypatch.setenv("SDA_ISOLATION_VOICE_DOUBAO_CLUSTER", "env-cluster")
    monkeypatch.setenv("SDA_ISOLATION_VOICE_GEMINI_API_KEY", "env-gm")
    monkeypatch.setenv("SDA_ISOLATION_VOICE_GEMINI_MODEL", "gemini-test")
    config = load_config("test", apply_env=True)
    doubao = config["isolation"]["voice"]["providers"]["doubao"]
    gemini = config["isolation"]["voice"]["providers"]["gemini"]
    assert doubao["app_id"] == "env-app"
    assert doubao["access_token"] == "env-token"
    assert doubao["cluster"] == "env-cluster"
    assert gemini["api_key"] == "env-gm"
    assert gemini["model"] == "gemini-test"
