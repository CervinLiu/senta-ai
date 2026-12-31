import json

from senta.core.config import load_config


def test_model_providers_json_env_is_loaded(monkeypatch):
    providers = [
        {
            "name": "kimi",
            "protocol": "openai_compat",
            "base_url": "https://example.invalid/v1",
            "api_key": "${KIMI_API_KEY}",
            "chat_model": "kimi-k3.1-pro",
        },
        {
            "name": "deepseek",
            "protocol": "openai_compat",
            "base_url": "https://example.invalid/v1",
            "api_key": "${DEEPSEEK_API_KEY}",
            "chat_model": "deepseek-flash",
        },
    ]
    monkeypatch.setenv("SDA_MODEL_PROVIDERS", json.dumps(providers))
    config = load_config("test")
    assert config["models"]["providers"] == providers
    serialized = json.dumps(config)
    assert "actual-kimi-secret" not in serialized
    assert "actual-deepseek-secret" not in serialized


def test_empty_model_providers_keeps_default_behavior(monkeypatch):
    monkeypatch.delenv("SDA_MODEL_PROVIDERS", raising=False)
    config = load_config("test")
    assert isinstance(config["models"].get("providers", []), list)
