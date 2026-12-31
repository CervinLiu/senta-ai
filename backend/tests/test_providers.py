"""多供应商真实模型适配器与审议混合池测试（SDA-MOD-007 / SDA-DEL-008）。

覆盖清单：
 1 OpenAI 兼容协议 chat 载荷形状与鉴权头
 2 OpenAI 兼容协议 chat 结构化约束注入
 3 OpenAI 兼容协议 vision 图像块
 4 OpenAI 兼容协议 embed 端点
 5 OpenAI 兼容协议 speech 上传（data URL 解码）
 6 Anthropic 协议 chat：x-api-key/anthropic-version/system 顶层/max_tokens 必填
 7 Anthropic 协议 vision：image block base64 source
 8 Anthropic 无 embed/speech：显式抛错不静默冒充
 9 两种协议构造期缺密钥均显式报错
10 HTTP 错误统一转 ModelUnavailableError
11 工厂多供应商装配（按名注册）
12 工厂 ${ENV_VAR} 密钥解析
13 工厂未知协议/缺密钥：跳过并记录 skipped_providers（不静默崩溃）
14 工厂旧式单适配器配置兼容
15 工厂 deliberation_pool 透传
16 审议混合池：真实适配器优先进入计划
17 审议混合池：显式 deliberation_pool 覆盖自动池
18 审议单分支失败不静默改路由（真实适配器故障）
19 审议混合池全真实适配器可跑通并产出共识
"""

from __future__ import annotations

import base64

import httpx
import pytest

from senta.core.errors import ModelUnavailableError
from senta.deliberation import DeliberationOrchestrator
from senta.kernel import SdaKernel
from senta.models.anthropic import AnthropicAdapter
from senta.models.base import ModelAdapter, ModelRequest, ModelResponse
from senta.models.factory import _resolve_secret, build_gateway
from senta.models.openai_compat import OpenAICompatAdapter


# ---------- HTTP  MockTransport 夹具 ----------

def _patch_transport(monkeypatch, handler) -> list[httpx.Request]:
    """把 httpx.Client 的传输层替换为 MockTransport；返回被捕获的请求列表。

    适配器内部用 `httpx.Client(timeout=...)` 构造客户端（模块级引用 httpx），
    因此补丁 httpx.Client 即可覆盖全部供应商适配器（测试结束自动还原）。
    """
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return handler(request)

    real_client = httpx.Client

    def _factory(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(_handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", _factory)
    return captured


def _json_response(payload: dict) -> httpx.Response:
    return httpx.Response(200, json=payload)


def _transport(handler):
    """显式注入 httpx.MockTransport；不替换全局 Client，也绝不访问真实网络。"""
    captured: list[httpx.Request] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return handler(request)

    return httpx.MockTransport(_handler), captured


_OPENAI_CHAT_BODY = {
    "choices": [{"message": {"content": "建议选择自建平台"}}],
    "model": "deepseek-chat",
    "usage": {"prompt_tokens": 11, "completion_tokens": 7},
}

_ANTHROPIC_CHAT_BODY = {
    "content": [{"type": "text", "text": "建议选择自建平台"}],
    "model": "claude-sonnet-4-5",
    "usage": {"input_tokens": 11, "output_tokens": 7},
}


def _simple_request(**kwargs) -> ModelRequest:
    base = dict(messages=[{"role": "user", "content": "如何分配预算"}])
    base.update(kwargs)
    return ModelRequest(**base)


# ---------- OpenAI 兼容协议 ----------

def test_openai_chat_payload_and_auth(monkeypatch):
    captured = _patch_transport(monkeypatch, lambda req: _json_response(_OPENAI_CHAT_BODY))
    adapter = OpenAICompatAdapter(base_url="https://api.example.com", api_key="sk-test",
                                  chat_model="deepseek-chat")
    response = adapter.chat(_simple_request())
    request = captured[0]
    assert request.url.path == "/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    import json
    payload = json.loads(request.content)
    assert payload["model"] == "deepseek-chat"
    assert payload["messages"] == [{"role": "user", "content": "如何分配预算"}]
    assert payload["temperature"] == 0.2 and payload["max_tokens"] == 1024
    assert response.content == "建议选择自建平台"
    assert (response.input_tokens, response.output_tokens) == (11, 7)
    assert response.adapter == "openai_compat" and response.provider == "openai_compat_endpoint"
    assert response.latency_ms >= 0


def test_openai_chat_structured_constraint(monkeypatch):
    captured = _patch_transport(monkeypatch, lambda req: _json_response(_OPENAI_CHAT_BODY))
    adapter = OpenAICompatAdapter(base_url="https://api.example.com", api_key="sk-test",
                                  chat_model="m")
    schema = {"type": "object", "properties": {"choice": {"type": "string"}}}
    adapter.chat(_simple_request(json_schema=schema))
    import json
    payload = json.loads(captured[0].content)
    assert payload["response_format"] == {"type": "json_object"}
    assert payload["messages"][0]["role"] == "system"
    assert "choice" in payload["messages"][0]["content"]


def test_openai_vision_image_blocks(monkeypatch):
    captured = _patch_transport(monkeypatch, lambda req: _json_response({
        "choices": [{"message": {"content": "图中是一个流程图"}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
    }))
    adapter = OpenAICompatAdapter(base_url="https://api.example.com", api_key="sk-test",
                                  chat_model="m", vision_model="vision-model")
    response = adapter.vision(_simple_request(
        messages=[{"role": "user", "content": "这是什么图"}],
        images=["data:image/png;base64,QUJD"]))
    import json
    payload = json.loads(captured[0].content)
    assert payload["model"] == "vision-model"
    content = payload["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "这是什么图"}
    assert content[1] == {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}
    assert response.content == "图中是一个流程图"


def test_openai_embed_endpoint(monkeypatch):
    captured = _patch_transport(monkeypatch, lambda req: _json_response(
        {"data": [{"embedding": [0.1, 0.2]}, {"embedding": [0.3, 0.4]}]}))
    adapter = OpenAICompatAdapter(base_url="https://api.example.com", api_key="sk-test",
                                  chat_model="m", embedding_model="embed-model")
    vectors = adapter.embed(["你好", "世界"])
    assert vectors == [[0.1, 0.2], [0.3, 0.4]]
    import json
    payload = json.loads(captured[0].content)
    assert captured[0].url.path == "/embeddings"
    assert payload == {"model": "embed-model", "input": ["你好", "世界"]}


def test_openai_speech_upload_decodes_data_url(monkeypatch):
    raw = b"RIFFfake-wav-bytes"
    data_url = "data:audio/wav;base64," + base64.b64encode(raw).decode()
    captured = _patch_transport(monkeypatch, lambda req: _json_response({"text": "转写文本"}))
    adapter = OpenAICompatAdapter(base_url="https://api.example.com", api_key="sk-test",
                                  chat_model="whisper-model")
    response = adapter.speech_to_text(_simple_request(audio=[data_url]))
    request = captured[0]
    assert request.url.path == "/audio/transcriptions"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = request.content
    assert raw in body  # multipart 上传的是解码后的原始字节
    assert b"whisper-model" in body
    assert response.content == "转写文本"


def test_openai_http_error_becomes_unavailable(monkeypatch):
    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    _patch_transport(monkeypatch, _handler)
    adapter = OpenAICompatAdapter(base_url="https://api.example.com", api_key="sk-test",
                                  chat_model="m")
    with pytest.raises(ModelUnavailableError):
        adapter.chat(_simple_request())


def test_openai_missing_key_rejected_at_construction():
    with pytest.raises(ModelUnavailableError):
        OpenAICompatAdapter(base_url="https://api.example.com", api_key="", chat_model="m")


# ---------- DeepSeek / Kimi 官方协议契约（全部使用 MockTransport，非 live） ----------

def test_deepseek_flash_contract_uses_thinking_and_real_usage():
    body = {
        "id": "chatcmpl-deepseek-contract",
        "model": "deepseek-flash",
        "choices": [{
            "message": {"content": "{\"choice\":\"A\"}", "reasoning_content": "不应被保存"},
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": 100,
            "completion_tokens": 40,
            "prompt_tokens_details": {"cached_tokens": 20},
            "completion_tokens_details": {"reasoning_tokens": 30},
        },
    }
    transport, captured = _transport(lambda _request: _json_response(body))
    adapter = OpenAICompatAdapter(
        base_url="https://api.deepseek.com",
        api_key="deepseek-test-secret",
        chat_model="deepseek-flash",
        provider_name="deepseek",
        adapter_name="deepseek",
        request_profile="deepseek",
        pricing={
            "input_per_million_cny": 2.4,
            "cached_input_per_million_cny": 0.048,
            "output_per_million_cny": 9.6,
        },
        transport=transport,
    )
    response = adapter.chat(_simple_request(
        capability="deep_reasoning",
        max_tokens=1800,
        json_schema={"type": "object", "properties": {"choice": {"type": "string"}}},
        metadata={"reasoning_effort": "max"},
    ))

    import json
    request = captured[0]
    payload = json.loads(request.content)
    assert str(request.url) == "https://api.deepseek.com/chat/completions"
    assert request.headers["authorization"] == "Bearer deepseek-test-secret"
    assert payload["model"] == "deepseek-flash"
    assert payload["max_tokens"] == 1800
    assert payload["thinking"] == {"type": "enabled"}
    assert payload["reasoning_effort"] == "max"
    assert payload["response_format"] == {"type": "json_object"}
    assert "temperature" not in payload
    assert response.adapter == response.provider == "deepseek"
    assert (response.input_tokens, response.output_tokens) == (100, 40)
    assert (response.input_cached_tokens, response.reasoning_tokens) == (20, 30)
    assert response.cost_cny == pytest.approx((80 * 2.4 + 20 * 0.048 + 40 * 9.6) / 1_000_000)
    assert response.raw == {"request_id": "chatcmpl-deepseek-contract", "finish_reason": "stop"}


def test_kimi_k31_pro_vision_contract_sends_base64_content_array():
    body = {
        "id": "chatcmpl-kimi-vision",
        "model": "kimi-k3.1-pro",
        "choices": [{"message": {"content": "图片中有一张预算表"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 21, "completion_tokens": 8},
    }
    transport, captured = _transport(lambda _request: _json_response(body))
    adapter = OpenAICompatAdapter(
        base_url="https://api.moonshot.cn/v1",
        api_key="kimi-test-secret",
        chat_model="kimi-k3.1-pro",
        vision_model="kimi-k3.1-pro",
        provider_name="kimi",
        adapter_name="kimi",
        request_profile="kimi",
        transport=transport,
    )
    response = adapter.vision(_simple_request(
        messages=[{"role": "user", "content": "读取预算表"}],
        images=["data:image/png;base64,QUJD"],
        max_tokens=1800,
    ))

    import json
    payload = json.loads(captured[0].content)
    content = payload["messages"][0]["content"]
    assert str(captured[0].url) == "https://api.moonshot.cn/v1/chat/completions"
    assert payload["model"] == "kimi-k3.1-pro"
    assert payload["max_completion_tokens"] == 1800
    assert "temperature" not in payload and "thinking" not in payload
    assert isinstance(content, list)  # 不得把视觉数组 JSON 序列化成字符串
    assert content == [
        {"type": "text", "text": "读取预算表"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}},
    ]
    assert response.content == "图片中有一张预算表"


def test_kimi_k31_pro_contract_omits_incompatible_sampling_and_tracks_cache_usage():
    body = {
        "id": "chatcmpl-kimi-contract",
        "model": "kimi-k3.1-pro",
        "choices": [{
            "message": {"content": "{\"choice\":\"B\"}", "reasoning_content": "不应被解析为 JSON"},
            "finish_reason": "stop",
        }],
        "usage": {
            "prompt_tokens": 309,
            "completion_tokens": 82,
            "prompt_tokens_details": {"cached_tokens": 20, "cache_write_tokens": 256},
            "completion_tokens_details": {"reasoning_tokens": 60},
        },
    }
    transport, captured = _transport(lambda _request: _json_response(body))
    adapter = OpenAICompatAdapter(
        base_url="https://api.moonshot.cn/v1",
        api_key="kimi-test-secret",
        chat_model="kimi-k3.1-pro",
        provider_name="kimi",
        adapter_name="kimi",
        request_profile="kimi",
        pricing={
            "input_per_million_cny": 13.0,
            "cached_input_per_million_cny": 1.3,
            "cache_write_per_million_cny": 26.0,
            "output_per_million_cny": 68.0,
        },
        transport=transport,
    )
    response = adapter.chat(_simple_request(
        capability="review",
        temperature=0.2,
        max_tokens=1800,
        json_schema={"type": "object", "properties": {"choice": {"type": "string"}}},
        metadata={"reasoning_effort": "high"},
    ))

    import json
    request = captured[0]
    payload = json.loads(request.content)
    assert str(request.url) == "https://api.moonshot.cn/v1/chat/completions"
    assert payload["model"] == "kimi-k3.1-pro"
    assert payload["max_completion_tokens"] == 1800
    assert payload["reasoning_effort"] == "high"
    assert "max_tokens" not in payload and "temperature" not in payload and "thinking" not in payload
    assert payload["response_format"]["type"] == "json_schema"
    assert payload["response_format"]["json_schema"]["strict"] is True
    assert response.adapter == response.provider == "kimi"
    assert (response.input_tokens, response.output_tokens) == (309, 82)
    assert (response.input_cached_tokens, response.input_cache_write_tokens) == (20, 256)
    assert response.reasoning_tokens == 60  # 已包含在 completion_tokens，不重复记账
    expected = (33 * 13.0 + 20 * 1.3 + 256 * 26.0 + 82 * 68.0) / 1_000_000
    assert response.cost_cny == pytest.approx(expected)
    assert "reasoning_content" not in response.raw


def test_provider_error_is_redacted_and_never_exposes_key():
    transport, _captured = _transport(
        lambda _request: httpx.Response(500, json={"error": {"message": "Bearer deepseek-test-secret"}})
    )
    adapter = OpenAICompatAdapter(
        base_url="https://api.deepseek.com/v1",
        api_key="deepseek-test-secret",
        chat_model="deepseek-flash",
        provider_name="deepseek",
        adapter_name="deepseek",
        request_profile="deepseek",
        transport=transport,
    )
    with pytest.raises(ModelUnavailableError) as raised:
        adapter.chat(_simple_request(capability="fast_chat"))
    assert "deepseek-test-secret" not in str(raised.value)
    assert raised.value.details == {"provider": "deepseek", "ambiguous": True, "status_code": 500}


def test_gateway_does_not_retry_uncertain_or_invalid_paid_response():
    # 200 已返回且 JSON Schema 不合法时，usage 必须入账，但不能再次请求或换模型重投。
    body = {
        "id": "chatcmpl-invalid-json",
        "model": "deepseek-flash",
        "choices": [{"message": {"content": "not-json"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
    }
    transport, captured = _transport(lambda _request: _json_response(body))
    adapter = OpenAICompatAdapter(
        base_url="https://api.deepseek.com/v1",
        api_key="deepseek-test-secret",
        chat_model="deepseek-flash",
        provider_name="deepseek",
        adapter_name="deepseek",
        request_profile="deepseek",
        pricing={"input_per_million_cny": 2.4, "output_per_million_cny": 9.6},
        transport=transport,
    )
    records: list[dict] = []
    from senta.models.gateway import ModelGateway

    gateway = ModelGateway(
        adapters={"deepseek": adapter, "mock": _StubRealAdapter()},
        routes={"structured_extract": "deepseek"},
        fallback_order=["mock"],
        on_call=records.append,
        daily_token_budget=10000,
    )
    parsed, response = gateway.chat(
        "structured_extract",
        [{"role": "user", "content": "提取字段"}],
        json_schema={"type": "object"},
        degrade_to=lambda: {"source": "rule"},
    )
    assert parsed == {"source": "rule"} and response.degraded is True
    assert len(captured) == 1  # MockTransport 捕获到恰好一次供应商请求，不是 live 测试
    assert [record["status"] for record in records] == ["invalid_response", "degraded"]
    assert records[0]["input_tokens"] == 11 and records[0]["output_tokens"] == 7
    assert records[0]["cost_cny"] == pytest.approx((11 * 2.4 + 7 * 9.6) / 1_000_000)


def test_gateway_does_not_turn_provider_401_into_mock_response():
    transport, captured = _transport(lambda _request: httpx.Response(401, json={"error": {}}))
    adapter = OpenAICompatAdapter(
        base_url="https://api.deepseek.com",
        api_key="deepseek-test-secret",
        chat_model="deepseek-flash",
        provider_name="deepseek",
        adapter_name="deepseek",
        request_profile="deepseek",
        transport=transport,
    )
    from senta.models.gateway import ModelGateway

    gateway = ModelGateway(
        adapters={"deepseek": adapter, "mock": _StubRealAdapter()},
        routes={"fast_chat": "deepseek"},
        fallback_order=[],
        daily_token_budget=10000,
    )
    with pytest.raises(ModelUnavailableError, match="HTTP 401"):
        gateway.chat("fast_chat", [{"role": "user", "content": "只调用 DeepSeek"}])
    assert len(captured) == 1  # 未调用 mock，也未重复提交到 DeepSeek


# ---------- Anthropic 协议 ----------

def test_anthropic_chat_headers_and_system_split(monkeypatch):
    captured = _patch_transport(monkeypatch, lambda req: _json_response(_ANTHROPIC_CHAT_BODY))
    adapter = AnthropicAdapter(api_key="ak-test", chat_model="claude-sonnet-4-5")
    response = adapter.chat(_simple_request(
        messages=[{"role": "system", "content": "你是决策顾问"},
                  {"role": "user", "content": "如何分配预算"}]))
    request = captured[0]
    assert request.url.path == "/v1/messages"
    assert request.headers["x-api-key"] == "ak-test"
    assert request.headers["anthropic-version"] == "2023-06-01"
    import json
    payload = json.loads(request.content)
    assert payload["system"] == "你是决策顾问"
    assert payload["messages"] == [{"role": "user", "content": "如何分配预算"}]
    assert payload["max_tokens"] == 1024  # Anthropic 必填
    assert response.content == "建议选择自建平台"
    assert (response.input_tokens, response.output_tokens) == (11, 7)


def test_anthropic_vision_image_source(monkeypatch):
    captured = _patch_transport(monkeypatch, lambda req: _json_response(
        {"content": [{"type": "text", "text": "一个柱状图"}],
         "usage": {"input_tokens": 9, "output_tokens": 4}}))
    adapter = AnthropicAdapter(api_key="ak-test", chat_model="claude-sonnet-4-5")
    response = adapter.vision(_simple_request(
        messages=[{"role": "user", "content": "描述图表"}],
        images=["data:image/jpeg;base64,QUJD"]))
    import json
    payload = json.loads(captured[0].content)
    content = payload["messages"][0]["content"]
    assert content[0] == {"type": "text", "text": "描述图表"}
    assert content[1] == {"type": "image",
                          "source": {"type": "base64", "media_type": "image/jpeg", "data": "QUJD"}}
    assert response.content == "一个柱状图"


def test_anthropic_embed_and_speech_explicit_unavailable():
    adapter = AnthropicAdapter(api_key="ak-test", chat_model="claude-sonnet-4-5")
    with pytest.raises(ModelUnavailableError, match="嵌入"):
        adapter.embed(["x"])
    with pytest.raises(ModelUnavailableError, match="语音"):
        adapter.speech_to_text(_simple_request(audio=["data:audio/wav;base64,QUJD"]))


def test_anthropic_missing_key_rejected_at_construction():
    with pytest.raises(ModelUnavailableError):
        AnthropicAdapter(api_key="")


# ---------- 工厂 ----------

def _provider_spec(**overrides) -> dict:
    spec = {
        "name": "deepseek", "protocol": "openai_compat",
        "base_url": "https://api.example.com", "api_key": "sk-x",
        "chat_model": "deepseek-chat",
    }
    spec.update(overrides)
    return spec


def test_factory_multi_provider_registration():
    gateway = build_gateway({"models": {"providers": [
        _provider_spec(),
        _provider_spec(name="claude", protocol="anthropic", api_key="ak-x"),
    ]}})
    assert "deepseek" in gateway.adapters
    assert "claude" in gateway.adapters
    assert isinstance(gateway.adapters["deepseek"], OpenAICompatAdapter)
    assert isinstance(gateway.adapters["claude"], AnthropicAdapter)
    assert gateway.adapters["deepseek"].chat_model == "deepseek-chat"
    assert gateway.skipped_providers == []


def test_factory_env_var_secret_resolution(monkeypatch):
    assert _resolve_secret("${SDA_TEST_KEY}", {"SDA_TEST_KEY": "resolved"}) == "resolved"
    assert _resolve_secret("${SDA_TEST_KEY}", {}) == ""
    assert _resolve_secret("literal") == "literal"
    monkeypatch.setenv("SDA_PROVIDER_KEY", "sk-from-env")
    gateway = build_gateway({"models": {"providers": [
        _provider_spec(name="env_provider", api_key="${SDA_PROVIDER_KEY}"),
    ]}})
    assert gateway.adapters["env_provider"].api_key == "sk-from-env"
    # 环境变量缺失 → 密钥为空 → 跳过该供应商并留痕（不静默崩溃）
    monkeypatch.delenv("SDA_PROVIDER_KEY")
    gateway2 = build_gateway({"models": {"providers": [
        _provider_spec(name="env_provider", api_key="${SDA_PROVIDER_KEY}"),
    ]}})
    assert "env_provider" not in gateway2.adapters
    assert any("env_provider" in entry for entry in gateway2.skipped_providers)


def test_factory_skips_broken_providers_without_crashing():
    gateway = build_gateway({"models": {"providers": [
        _provider_spec(name="good", api_key="sk-ok"),
        _provider_spec(name="no_key", api_key=""),
        _provider_spec(name="bad_proto", protocol="websocket"),
    ]}})
    assert "good" in gateway.adapters
    assert "no_key" not in gateway.adapters
    assert "bad_proto" not in gateway.adapters
    # 跳过必须留痕（不静默）：其余适配器与 Mock 照常工作
    assert len(gateway.skipped_providers) == 2
    assert any("no_key" in entry for entry in gateway.skipped_providers)
    assert any("bad_proto" in entry for entry in gateway.skipped_providers)
    assert "mock" in gateway.adapters


def test_factory_legacy_single_adapter_compat():
    gateway = build_gateway({"models": {
        "enabled": True,
        "base_url": "https://legacy.example.com",
        "api_key": "sk-legacy",
        "chat_model": "legacy-model",
    }})
    assert isinstance(gateway.adapters.get("openai_compat"), OpenAICompatAdapter)
    assert gateway.adapters["openai_compat"].chat_model == "legacy-model"


def test_factory_deliberation_pool_passthrough():
    gateway = build_gateway({"models": {
        "providers": [
            _provider_spec(name="a", api_key="k1"),
            _provider_spec(name="b", api_key="k2"),
        ],
        "deliberation_pool": ["a", "b"],
    }})
    assert gateway.deliberation_pool == ["a", "b"]


# ---------- 审议混合池（SDA-DEL-008） ----------

class _StubRealAdapter(ModelAdapter):
    """测试用真实适配器替身：输出符合审议 RESPONSE_SCHEMA 的确定性 JSON，可注入故障。"""

    name = "fake_real"
    supports = {"deep_reasoning", "review"}

    def __init__(self, fail: bool = False):
        self.fail = fail

    def chat(self, request: ModelRequest) -> ModelResponse:
        if self.fail:
            raise ModelUnavailableError("真实端点不可达（注入故障）")
        payload = request.metadata.get("deliberation") or {}
        parsed = {
            "stance": "support",
            "top_option_id": "opt-a",
            "scores": {"opt-a": 0.8, "opt-b": 0.4},
            "reasoning": ["真实适配器观点：团队可控、长期成本低"],
            "concerns": ["需关注交付节奏"],
            "model_ref": self.name,
            "round": int(payload.get("round", 1)),
        }
        import json
        content = json.dumps(parsed, ensure_ascii=False)
        return ModelResponse(content=content, parsed=parsed, model="stub-model",
                             adapter=self.name, provider="stub",
                             input_tokens=8, output_tokens=12)


def _mixed_studio(fail_stub: bool = False, pool: list[str] | None = None):
    kernel = SdaKernel(config={"storage": {"backend": "memory"}})
    gateway = build_gateway({"models": {"deliberation_pool": pool or []}})
    gateway.adapters["fake_real"] = _StubRealAdapter(fail=fail_stub)
    orchestrator = DeliberationOrchestrator(kernel, gateway)
    project = kernel.create_project("混合池测试", "真实适配器+人格Mock混合审议")
    decision = kernel.create_decision(project.project_id, "自建还是采购")
    return kernel, gateway, orchestrator, decision


def _setup_context(kernel, decision):
    kernel.update_decision_context(decision.decision_id, {
        "options": [
            {"option_id": "opt-a", "name": "自建平台", "attributes": {"cost": 70, "value": 90}},
            {"option_id": "opt-b", "name": "采购SaaS", "attributes": {"cost": 40, "value": 60}},
        ],
        "preferences": [
            {"preference_id": "p1", "dimension": "value", "weight": 0.6, "direction": "max"},
            {"preference_id": "p2", "dimension": "cost", "weight": 0.4, "direction": "min"},
        ],
        "facts": [{"fact_id": "f1", "statement": "团队6人"}],
    })


def test_mixed_pool_prefers_real_adapters():
    kernel, gateway, orchestrator, decision = _mixed_studio()
    _setup_context(kernel, decision)
    deliberation = orchestrator.create_deliberation(decision.decision_id, title="混合池")
    adapters = {a.adapter for a in deliberation.assignments}
    assert "fake_real" in adapters  # 真实适配器优先进入计划
    assert any(a.startswith("persona_") for a in adapters)  # 人格 Mock 补齐


def test_mixed_pool_explicit_config_overrides_auto():
    kernel, gateway, orchestrator, decision = _mixed_studio(pool=["persona_a", "persona_b"])
    _setup_context(kernel, decision)
    deliberation = orchestrator.create_deliberation(decision.decision_id, title="显式池")
    adapters = {a.adapter for a in deliberation.assignments}
    assert "fake_real" not in adapters
    assert adapters <= {"persona_a", "persona_b"}


def test_mixed_pool_single_branch_failure_not_silently_rerouted():
    kernel, gateway, orchestrator, decision = _mixed_studio(fail_stub=True)
    _setup_context(kernel, decision)
    deliberation = orchestrator.create_deliberation(decision.decision_id, title="故障分支")
    result = orchestrator.run(deliberation.deliberation_id)
    failed = [r for r in orchestrator.list_responses(deliberation.deliberation_id)
              if str(r.status) == "failed"]
    succeeded = [r for r in orchestrator.list_responses(deliberation.deliberation_id)
                 if str(r.status) == "succeeded"]
    assert failed and all(r.adapter == "fake_real" for r in failed)
    assert succeeded  # 其他分支不受影响
    # 故障分支的错误原因如实记录，未被静默吞掉
    assert all("端点不可达" in (r.error or "") for r in failed)
    assert str(result.status) in ("completed", "degraded")


def test_mixed_pool_real_adapters_produce_consensus():
    kernel, gateway, orchestrator, decision = _mixed_studio()
    _setup_context(kernel, decision)
    deliberation = orchestrator.create_deliberation(decision.decision_id, title="全真实池")
    orchestrator.run(deliberation.deliberation_id)
    consensus = orchestrator.get_consensus(deliberation.deliberation_id)
    assert consensus is not None
    assert "fake_real" in consensus.statistics["adapters_used"]
