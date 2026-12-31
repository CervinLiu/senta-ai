"""Profile 配置加载：base.yaml + {profile}.yaml + 环境变量覆盖。

Profile: dev | test | production | competition。
比赛 Profile 不新建代码分支，只通过本机制覆盖行为开关。
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from senta.core.errors import ValidationError

_ENV_PREFIX = "SDA_"
_DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

# 环境变量名 -> (配置路径, 转换器)
_ENV_MAP: list[tuple[str, tuple[str, ...], Any]] = [
    ("SDA_PROFILE", ("profile",), str),
    ("SDA_DATA_DIR", ("storage", "data_dir"), str),
    ("SDA_DB_URL", ("storage", "db_url"), str),
    # 客户容器入口（hosted.customer_config）用 SDA_OBJECT_DIR 指定证据原件目录；
    # load_config 也必须识别它，否则 `senta backup` 会按 data_dir 派生出
    # ./data/objects，与容器实际写入的 /data/objects 不一致，备份包漏掉原件。
    # （2026-11-07 部署备份一致性修复）
    ("SDA_OBJECT_DIR", ("storage", "object_dir"), str),
    ("SDA_API_HOST", ("api", "host"), str),
    ("SDA_API_PORT", ("api", "port"), int),
    ("SDA_API_KEY", ("api", "api_key"), str),
    ("SDA_CORS_ORIGINS", ("api", "cors_origins"), lambda v: [s for s in v.split(",") if s]),
    ("SDA_LOG_LEVEL", ("logging", "level"), str),
    ("SDA_LOG_JSON", ("logging", "json"), lambda v: v.lower() in ("1", "true", "yes")),
    ("SDA_MODEL_ENABLED", ("models", "enabled"), lambda v: v.lower() in ("1", "true", "yes")),
    ("SDA_MODEL_BASE_URL", ("models", "base_url"), str),
    ("SDA_MODEL_API_KEY", ("models", "api_key"), str),
    ("SDA_MODEL_CHAT_MODEL", ("models", "chat_model"), str),
    # 多供应商模型池（SDA-MOD-007）：JSON 数组，密钥仅通过 ${ENV_VAR} 引用
    ("SDA_MODEL_PROVIDERS", ("models", "providers"), json.loads),
    ("SDA_MODEL_VISION_MODEL", ("models", "vision_model"), str),
    ("SDA_MODEL_EMBEDDING_MODEL", ("models", "embedding_model"), str),
    ("SDA_MODEL_TIMEOUT_SECONDS", ("models", "timeout_seconds"), int),
    ("SDA_MODEL_MONTHLY_BUDGET_CNY", ("models", "monthly_budget_cny"), float),
    ("SDA_MODEL_DAILY_TOKEN_BUDGET", ("models", "daily_token_budget"), int),
    ("SDA_COMPETITION_MODE", ("competition", "enabled"), lambda v: v.lower() in ("1", "true", "yes")),
    # 部署治理（SDA-DEP-002）：限流与错误告警的生产运维开关
    ("SDA_RATE_LIMIT_ENABLED", ("server", "rate_limit", "enabled"),
     lambda v: v.lower() in ("1", "true", "yes")),
    ("SDA_RATE_LIMIT_RPM", ("server", "rate_limit", "requests_per_minute"), int),
    ("SDA_ALERTING_ENABLED", ("server", "alerting", "enabled"),
     lambda v: v.lower() in ("1", "true", "yes")),
    ("SDA_ALERTING_ERROR_THRESHOLD", ("server", "alerting", "error_threshold"), int),
    ("SDA_ALERTING_WINDOW_SECONDS", ("server", "alerting", "window_seconds"), float),
    ("SDA_ALERTING_COOLDOWN_SECONDS", ("server", "alerting", "cooldown_seconds"), float),
    ("SDA_ALERTING_WEBHOOK_URL", ("server", "alerting", "webhook_url"), str),
    ("SDA_TENANT_HEADER", ("api", "tenant_header"), str),
    # 安全认证层（SDA-SEC-001/002）：密钥佐料、令牌密钥、入网与防爆破参数
    ("SDA_AUTH_PEPPER", ("auth", "pepper"), str),
    ("SDA_AUTH_TOKEN_SECRET", ("auth", "token_secret"), str),
    ("SDA_AUTH_PAIRING_TTL_SECONDS", ("auth", "pairing_ttl_seconds"), int),
    ("SDA_AUTH_FAILURE_THRESHOLD", ("auth", "auth_failure_threshold"), int),
    ("SDA_AUTH_FAILURE_WINDOW_SECONDS", ("auth", "auth_failure_window_seconds"), float),
    ("SDA_AUTH_LOCK_SECONDS", ("auth", "auth_lock_seconds"), float),
    # 内测码登录（2.0.0，2026-11-08）：可选固定名单，逗号分隔；留空则随机生成 20 个。
    # 仅在首次生成时生效，之后以数据库中独立保存的名单为准。
    ("SENTA_GUEST_CODES", ("auth", "guest_codes"), str),
    # 管理面休眠预留（SDA-SEC-003，2.0.0）：放权开关仅部署侧，默认关
    ("SDA_ADMIN_ENABLED", ("api", "admin", "enabled"),
     lambda v: v.lower() in ("1", "true", "yes")),
    ("SDA_AUTH_DEVICE_WINDOW_SECONDS", ("auth", "device_timestamp_window_seconds"), int),
    # 国际化（SDA-I18N-001）：默认语言
    ("SDA_I18N_DEFAULT_LOCALE", ("i18n", "default_locale"), str),
    # 隔离体系（SDA-ISO-001/002/003，1.0.17）：工作区根目录与用户头
    ("SDA_ISOLATION_WORKSPACE_ROOT", ("isolation", "workspace_root"), str),
    ("SDA_ISOLATION_USER_HEADER", ("isolation", "user_header"), str),
    ("SDA_ISOLATION_MAX_FILE_SIZE", ("isolation", "sandbox", "max_file_size_bytes"), int),
    ("SDA_ISOLATION_MAX_OUTPUT_SIZE", ("isolation", "sandbox", "max_output_size_bytes"), int),
    ("SDA_ISOLATION_MAX_EXECUTION_SECONDS",
     ("isolation", "sandbox", "max_execution_seconds"), float),
    ("SDA_ISOLATION_MAX_CONCURRENT_TOOLS",
     ("isolation", "sandbox", "max_concurrent_tools"), int),
    ("SDA_ISOLATION_NETWORK_ACCESS",
     ("isolation", "sandbox", "network_access"), lambda v: v.lower() in ("1", "true", "yes")),
    # 语音通道（SDA-VOICE-001，1.0.17）：云端通道协议预留，默认关闭
    ("SDA_ISOLATION_VOICE_CLOUD_ENABLED",
     ("isolation", "voice", "cloud_enabled"), lambda v: v.lower() in ("1", "true", "yes")),
    # 语音双供应商（SDA-VOICE-002，2.0.0）：豆包（大陆/港澳台）+ Gemini（海外）
    # 密钥只经环境变量注入，禁止进日志与审计；缺失即不注册该通道
    ("SDA_ISOLATION_VOICE_DOUBAO_APP_ID",
     ("isolation", "voice", "providers", "doubao", "app_id"), str),
    ("SDA_ISOLATION_VOICE_DOUBAO_TOKEN",
     ("isolation", "voice", "providers", "doubao", "access_token"), str),
    ("SDA_ISOLATION_VOICE_DOUBAO_CLUSTER",
     ("isolation", "voice", "providers", "doubao", "cluster"), str),
    ("SDA_ISOLATION_VOICE_GEMINI_API_KEY",
     ("isolation", "voice", "providers", "gemini", "api_key"), str),
    ("SDA_ISOLATION_VOICE_GEMINI_MODEL",
     ("isolation", "voice", "providers", "gemini", "model"), str),
    # 区域模型路由（SDA-GOV-008，1.0.17）：JSON 形态经环境变量注入
    ("SDA_REGION_POLICY", ("isolation", "region_policy"), json.loads),
    ("SDA_MODEL_REGIONS", ("models", "regions"), json.loads),
    # GeoIP 地理库（SDA-GOV-009，2.0.0）：库路径；缺失/损坏即不猜（unknown）
    ("SDA_ISOLATION_GEOIP_DB_PATH", ("isolation", "geoip", "db_path"), str),
]

VALID_PROFILES = {"dev", "test", "production", "competition"}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _set_path(config: dict, path: tuple[str, ...], value: Any) -> None:
    node = config
    for part in path[:-1]:
        node = node.setdefault(part, {})
    node[path[-1]] = value


def _load_yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def load_config(
    profile: str | None = None,
    config_dir: str | Path | None = None,
    apply_env: bool = True,
) -> dict:
    config_dir = Path(config_dir or os.environ.get("SDA_CONFIG_DIR", _DEFAULT_CONFIG_DIR))
    profile = profile or os.environ.get("SDA_PROFILE", "dev")
    if profile not in VALID_PROFILES:
        raise ValidationError(f"未知 Profile: {profile}，可选: {sorted(VALID_PROFILES)}")

    config = _load_yaml(config_dir / "base.yaml")
    config = _deep_merge(config, _load_yaml(config_dir / f"{profile}.yaml"))
    config["profile"] = profile

    if apply_env:
        for env_name, path, converter in _ENV_MAP:
            raw = os.environ.get(env_name)
            if raw is None or raw == "":
                continue
            try:
                _set_path(config, path, converter(raw))
            except (ValueError, TypeError) as exc:
                raise ValidationError(f"环境变量 {env_name} 解析失败: {exc}") from exc

    # competition Profile 的行为约束：强制离线、强制阻断外部执行
    if config.get("profile") == "competition":
        config.setdefault("competition", {})
        config["competition"]["enabled"] = True
        config["models"]["enabled"] = False
        config["competition"]["block_external_execution"] = True

    return config


@lru_cache(maxsize=8)
def get_config(profile: str | None = None) -> dict:
    # lru_cache 要求可哈希参数；返回前拷贝，避免调用方污染
    import copy

    return copy.deepcopy(load_config(profile))
