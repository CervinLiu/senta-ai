"""核心基元测试：ID、时间、错误、事件、哈希、版本、配置。"""

from __future__ import annotations

import pytest

from senta.core import (
    check_compatible,
    content_hash,
    error_envelope,
    new_decision_id,
    new_evidence_id,
    new_project_id,
    new_trace_id,
    stable_hash,
    utc_now,
    HighRiskBlockedError,
    ValidationError,
)
from senta.core.config import load_config
from senta.core.ids import is_valid_project_id


def test_project_id_format():
    pid = new_project_id()
    assert is_valid_project_id(pid)
    assert pid.startswith("P-")


def test_child_ids_embed_project():
    pid = new_project_id()
    assert new_decision_id(pid, 1).startswith(f"D-{pid}-")
    assert new_evidence_id(pid, 7).endswith("-000007")


def test_error_envelope_shape():
    err = HighRiskBlockedError("付款被阻断")
    env = err.to_envelope()
    assert set(env["error"]) == {"code", "message", "retryable", "details"}
    assert env["error"]["code"] == "high_risk_blocked"


def test_validation_error_envelope_helper():
    env = error_envelope("validation_error", "坏输入")
    assert env["error"]["retryable"] is False


def test_stable_hash_order_independent():
    a = stable_hash({"x": 1, "y": [1, 2]})
    b = stable_hash({"y": [1, 2], "x": 1})
    assert a == b


def test_content_hash_bytes_text_equal():
    assert content_hash("abc") == content_hash(b"abc")


def test_trace_id_unique():
    ids = {new_trace_id() for _ in range(100)}
    assert len(ids) == 100


def test_utc_now_is_tz_aware():
    assert utc_now().tzinfo is not None


def test_version_compat():
    assert check_compatible("1.0")
    assert check_compatible("1.5")
    assert not check_compatible("2.0")


def test_profiles_load():
    for profile in ("dev", "test", "production", "competition"):
        config = load_config(profile, apply_env=False)
        assert config["profile"] == profile
        assert config["api"]["prefix"] == "/v1"


def test_unknown_profile_rejected():
    with pytest.raises(ValidationError):
        load_config("staging", apply_env=False)


def test_competition_profile_forces_offline_and_block():
    config = load_config("competition", apply_env=False)
    assert config["models"]["enabled"] is False
    assert config["competition"]["block_external_execution"] is True
