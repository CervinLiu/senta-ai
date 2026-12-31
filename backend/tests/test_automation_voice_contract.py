"""自动化结构化间隔 / production 禁用语音契约；无模型或外部服务调用。"""
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from starlette.requests import Request

from senta.api.deps import require_api_key
from senta.api.routers import automations, evidence
from senta.automation import AutomationScheduler
from senta.core.errors import SDAError, ValidationError
from senta.domain.automation import TriggerKind
from senta.evidence.speech import RawOnlySpeechAdapter, SpeechAnalysis, SpeechAnalyzer, WhisperEngine
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


@pytest.fixture
def kernel():
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"}, "api": {}},
        storage=MemoryStorageAdapter(),
    )


def minimal_app(kernel, config=None):
    """仅装配待测路由；鉴权在测试内覆盖，不创建密钥/模型服务。"""
    app = FastAPI()
    app.state.kernel = kernel
    app.state.config = config or kernel.config
    app.state.scheduler = AutomationScheduler(kernel)
    app.dependency_overrides[require_api_key] = lambda: None
    app.include_router(automations.router, prefix="/v2")
    app.include_router(evidence.router, prefix="/v2")

    @app.exception_handler(SDAError)
    async def error_handler(request, exc):
        return JSONResponse({"ok": False, "data": None, **exc.to_envelope()}, status_code=400)

    return app


@pytest.mark.parametrize("spec", [
    {}, {"note": "每周一09:00"}, {"cron": "0 9 * * *"},
    *({"interval_seconds": value} for value in [None, 0, -1, True, "3600", 1.5, [], {}]),
])
def test_schedule_rejects_missing_or_invalid_interval_without_persisting(kernel, spec):
    project = kernel.create_project("间隔校验")
    scheduler = AutomationScheduler(kernel)
    with pytest.raises(ValidationError):
        scheduler.create(project.project_id, "无效", "schedule", spec, {"kind": "notify"})
    assert scheduler.list(project.project_id) == []
    assert kernel.get_project(project.project_id).automation_seq == 0


@pytest.mark.parametrize("kind", [kind.value for kind in TriggerKind])
def test_actual_trigger_values_are_accepted(kernel, kind):
    project = kernel.create_project("触发值")
    spec = {"interval_seconds": 3600} if kind == "schedule" else {}
    automation = AutomationScheduler(kernel).create(project.project_id, "规则", kind, spec, {"kind": "notify"})
    assert automation.trigger["kind"] == kind


@pytest.mark.parametrize("kind, spec, action", [
    ("cron", {}, {"kind": "notify"}),
    ([], {}, {"kind": "notify"}),
    ("schedule", [], {"kind": "notify"}),
    ("schedule", {"interval_seconds": 3600}, {"type": "re_evaluate"}),
    ("schedule", {"interval_seconds": 3600}, {"kind": "reevaluate"}),
    ("schedule", {"interval_seconds": 3600}, {"kind": []}),
    ("schedule", {"interval_seconds": 3600}, None),
])
def test_invalid_trigger_and_action_contract(kernel, kind, spec, action):
    project = kernel.create_project("结构校验")
    with pytest.raises(ValidationError):
        AutomationScheduler(kernel).create(project.project_id, "无效", kind, spec, action)


def test_schedule_reevaluation_and_interval_without_background_thread(kernel, monkeypatch):
    project = kernel.create_project("定时重评")
    calls = []
    monkeypatch.setattr(kernel, "evaluate_decision", lambda decision_id: (
        calls.append(decision_id) or SimpleNamespace(recommended_option_id="O1")
    ))
    scheduler = AutomationScheduler(kernel)
    scheduler.create(project.project_id, "重评", "schedule", {"interval_seconds": 3600},
                     {"kind": "re_evaluate", "decision_id": "D1"})
    now = datetime(2026, 11, 7)
    assert scheduler.tick(now)[0].outcome == "evaluated"
    assert scheduler.tick(now + timedelta(seconds=3599)) == []
    assert scheduler.tick(now + timedelta(seconds=3600))[0].outcome == "evaluated"
    assert calls == ["D1", "D1"]
    assert scheduler._thread is None


def test_no_notifier_is_explicitly_unavailable_and_persisted(kernel):
    project = kernel.create_project("无通知器")
    scheduler = AutomationScheduler(kernel)
    scheduler.create(project.project_id, "通知", "schedule", {"interval_seconds": 3600}, {"kind": "notify"})
    run = scheduler.tick()[0]
    assert run.outcome == "unavailable"
    assert run.detail["reason"] == "notifier_not_configured"
    assert run.detail["delivery_status"] == "unavailable"
    assert scheduler.runs(project.project_id)[0].outcome != "notified"


@pytest.mark.parametrize("trigger", [None, {}, {"kind": []}, {"kind": "schedule", "spec": {"note": "每天"}}])
def test_route_rejects_unstructured_trigger(kernel, trigger):
    project = kernel.create_project("API校验")
    client = TestClient(minimal_app(kernel))
    response = client.post("/v2/automations", json={"project_id": project.project_id, "trigger": trigger})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "validation_error"


def disabled_config():
    return {"profile": "production", "api": {}, "isolation": {
        "voice": {"local_enabled": False, "cloud_enabled": False},
    }}


def test_production_upload_and_reextract_raw_only_even_with_available_engine(kernel, monkeypatch):
    project = kernel.create_project("仅原件")
    app = minimal_app(kernel, disabled_config())

    def forbidden(*args, **kwargs):
        pytest.fail("禁用语音不得装配/调用 Whisper 或网关")

    monkeypatch.setattr(WhisperEngine, "available", lambda self: True)
    monkeypatch.setattr(WhisperEngine, "__init__", forbidden)
    monkeypatch.setattr(evidence, "default_speech_analyzer", forbidden)
    app.state.gateway = SimpleNamespace(speech_to_text=forbidden)
    raw = b"original-audio-preserved-even-without-decoding"
    client = TestClient(app)
    uploaded = client.post(f"/v2/projects/{project.project_id}/evidence",
                           files={"file": ("recording.wav", raw, "audio/wav")})
    assert uploaded.status_code == 200, uploaded.text
    data = uploaded.json()["data"]
    assert data["analysis"]["degraded"] is True
    assert data["fact_candidates"] == []
    stored = kernel.get_evidence(data["evidence_id"])
    assert kernel.storage.objects().get(stored.raw_ref) == raw
    assert stored.extracted_text == ""
    assert stored.extraction_meta["status"] == "unavailable"
    assert stored.extraction_meta["reason"] == "speech_disabled_by_config"
    assert stored.extraction_meta["raw_only"] is True
    assert stored.extraction_meta["gateway"] is False
    assert stored.extraction_meta["engine"] == "none"
    extracted = client.post(f"/v2/evidence/{stored.evidence_id}/extract")
    assert extracted.status_code == 200, extracted.text
    second = kernel.get_evidence(extracted.json()["data"]["evidence_id"])
    assert second.extraction_meta["status"] == "unavailable"
    assert kernel.storage.objects().get(second.raw_ref) == raw


def test_raw_only_adapter_is_empty_and_explicit():
    adapter = RawOnlySpeechAdapter()
    assert adapter.analyze(b"not-decoded") == []
    detailed = adapter.analyze_detailed(b"not-decoded")
    assert detailed.text == "" and detailed.segments == []
    assert detailed.meta["available"] is False
    assert detailed.meta["degrade_reason"]


def test_test_profile_default_local_behavior_is_compatible(kernel, monkeypatch):
    config = disabled_config()
    config["profile"] = "test"
    app = minimal_app(kernel, config)
    request = Request({"type": "http", "app": app, "headers": []})
    called = []
    sentinel = RawOnlySpeechAdapter()
    monkeypatch.setattr(evidence, "default_speech_analyzer", lambda gateway: (called.append(gateway) or sentinel))
    assert evidence._ingestor(request).speech is sentinel
    assert called == [None]
    # 默认工厂自身仍保留 SpeechAnalyzer / local adapter，不进行转写或模型加载。
    from senta.evidence.speech import default_speech_analyzer
    assert isinstance(default_speech_analyzer(), SpeechAnalyzer)
