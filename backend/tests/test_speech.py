"""语音转写测试（SDA-EVID-003）：引擎探测、真实转写、时间段/词级时间、降级、混合、摄取。

覆盖清单：
 1 引擎可用性探测           2 真实英文转写 + 时间段     3 词级时间戳结构
 4 静音音频不崩溃           5 损坏音频显式降级         6 空输入报错
 7 Mock 语音结构化          8 网关语音结构化调用       9 网关不可用降级本地
10 混合：本地主干 + 网关留档 11 混合：双失败显式降级    12 音频摄取入库
13 摄取降级路径             14 类型探测                15 SQLite 隔离（F-09 回归）
16 API 上传音频证据
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import pytest

from senta.core.errors import ModelUnavailableError
from senta.core.errors import ValidationError as SdaValidationError
from senta.evidence import (
    EvidenceIngestor,
    SpeechAnalyzer,
    WhisperEngine,
    WhisperSpeechAdapter,
    default_speech_analyzer,
    transcript_region,
)
from senta.evidence.schemas import SpeechAnalysisResult
from senta.evidence.speech import GatewaySpeechAdapter, _mmss
from senta.kernel import SdaKernel
from senta.models.gateway import ModelGateway
from senta.models.mock import MockAdapter

# ---------- 夹具 ----------


@pytest.fixture()
def kernel() -> SdaKernel:
    return SdaKernel(config={"storage": {"backend": "memory"}})


@pytest.fixture()
def project(kernel):
    return kernel.create_project("语音测试项目", "SDA-EVID-003")


@pytest.fixture()
def mock_gateway() -> ModelGateway:
    return ModelGateway({"mock": MockAdapter()}, {"speech": "mock"})


def _has_engine() -> bool:
    """faster-whisper 可导入且 tiny 模型已缓存（离线环境不触发下载）。"""
    return WhisperEngine().available()


def _has_tts() -> bool:
    return bool(shutil.which("espeak-ng") or shutil.which("espeak"))


def _tts_wav(text: str, lang: str = "en") -> bytes:
    """espeak 合成确定性测试音频（本地 TTS，无网络依赖）。"""
    binary = shutil.which("espeak-ng") or shutil.which("espeak")
    if binary is None:
        pytest.skip("espeak 未安装")
    handle, path = tempfile.mkstemp(suffix=".wav")
    try:
        subprocess.run(
            [binary, "-v", lang, text, "-w", path],
            check=True, capture_output=True, timeout=120,
        )
        return Path(path).read_bytes()
    finally:
        Path(path).unlink(missing_ok=True)


def _silence_wav(seconds: float = 1.0, rate: int = 16000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\x00\x00" * int(seconds * rate))
    return buffer.getvalue()


# ---------- 1 引擎探测 ----------

def test_engine_availability_and_reason():
    engine = WhisperEngine()
    installed = engine.installed()
    assert isinstance(installed, bool)
    if installed:
        assert engine.version() != ""
        assert engine.repo_id().startswith("Systran/faster-whisper-")
        if not _has_engine():
            assert "模型未缓存" in engine.unavailable_reason()
    else:
        assert not engine.available()
        assert "faster-whisper" in engine.unavailable_reason()


def test_missing_engine_reports_reason(monkeypatch):
    engine = WhisperEngine(model_size="tiny")
    monkeypatch.setattr(WhisperEngine, "installed", lambda self: False)
    assert engine.available() is False
    assert "faster-whisper" in engine.unavailable_reason()


# ---------- F-66 回归：模型缓存可用性判据 ----------

def _make_hf_cache(root: Path, files: tuple[str, ...], model_size: str = "tiny") -> None:
    """按 HuggingFace 缓存布局构造一个模型快照目录（只放指定文件）。"""
    repo_dir = "models--" + f"Systran/faster-whisper-{model_size}".replace("/", "--")
    snapshot = root / repo_dir / "snapshots" / "abc123"
    snapshot.mkdir(parents=True, exist_ok=True)
    for name in files:
        (snapshot / name).write_text("{}", encoding="utf-8")


def _isolate_hf_roots(monkeypatch, tmp_path: Path) -> None:
    """隔离 HF_HOME 与用户主目录缓存，避免本机真实缓存干扰判据断言。"""
    fake_home = tmp_path / "fake_home"
    fake_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HF_HOME", str(fake_home / "hub"))
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))


def test_engine_available_with_minimal_cache_files(monkeypatch, tmp_path):
    """F-66 回归：缓存里只有推理必需文件（无 README/.gitattributes）也应判定可用。

    历史缺陷：available() 用 snapshot_download(local_files_only=True) 的
    "全量快照完整"当判据，而预热只下载 config.json/model.bin/tokenizer.json/
    vocabulary.txt，导致已预热环境的语音链路被永久误判为降级。
    """
    monkeypatch.setattr(WhisperEngine, "installed", lambda self: True)
    _isolate_hf_roots(monkeypatch, tmp_path)
    _make_hf_cache(tmp_path, ("config.json", "model.bin"))
    engine = WhisperEngine(model_size="tiny", download_root=str(tmp_path))
    assert engine.available() is True
    assert engine.unavailable_reason() == ""


def test_engine_unavailable_when_required_file_missing(monkeypatch, tmp_path):
    """F-66 回归：缺推理必需文件时必须显式不可用并给出原因，不得静默降级。"""
    monkeypatch.setattr(WhisperEngine, "installed", lambda self: True)
    _isolate_hf_roots(monkeypatch, tmp_path)
    _make_hf_cache(tmp_path, ("config.json",))
    engine = WhisperEngine(model_size="tiny", download_root=str(tmp_path))
    assert engine.available() is False
    assert "model.bin" in engine.unavailable_reason()


def test_engine_unavailable_when_cache_absent(monkeypatch, tmp_path):
    """F-66 回归：完全没有缓存时给出"模型未缓存"原因与镜像提示。"""
    monkeypatch.setattr(WhisperEngine, "installed", lambda self: True)
    _isolate_hf_roots(monkeypatch, tmp_path)
    engine = WhisperEngine(model_size="tiny", download_root=str(tmp_path / "empty"))
    assert engine.available() is False
    assert "模型未缓存" in engine.unavailable_reason()
    assert "HF_ENDPOINT" in engine.unavailable_reason()


# ---------- 2 真实转写 ----------

def test_real_transcription_with_segments():
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    adapter = WhisperSpeechAdapter()
    analysis = adapter.analyze_detailed(_tts_wav("hello world this is a test"))
    assert analysis.meta["engine"] == "faster-whisper"
    assert analysis.meta["degraded"] is False
    assert analysis.text != ""
    assert "hello" in analysis.text.lower()
    assert analysis.segments, "应有至少一个转写段"
    previous_end = -1.0
    for seg in analysis.segments:
        assert seg.start >= previous_end - 0.01  # 时间段单调不重叠
        assert seg.end > seg.start
        assert seg.speaker is None  # 引擎不支持说话人分离，不伪造（D-041）
        previous_end = seg.end
    assert analysis.meta["language"] == "en"
    assert analysis.meta["duration"] > 0


def test_word_level_timestamps():
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    analysis = WhisperSpeechAdapter().analyze_detailed(_tts_wav("hello world this is a test"))
    words = [w for seg in analysis.segments for w in seg.words]
    assert words, "word_timestamps 应产出词级时间"
    for word in words:
        assert word["end"] >= word["start"] >= 0
        assert word["word"].strip() != ""
    assert analysis.meta["words"] == len(words)


def test_diarization_recorded_as_unsupported():
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    analysis = WhisperSpeechAdapter().analyze_detailed(_tts_wav("hello world this is a test"))
    assert analysis.meta["diarization"] == "unsupported"
    assert analysis.meta["speakers"] == 0


# ---------- 3 边界输入 ----------

def test_silence_does_not_crash():
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    analysis = WhisperSpeechAdapter().analyze_detailed(_silence_wav(1.0), "audio/wav")
    # 数字静音是合法输入：能量预检判定无语音内容，不走模型、不崩溃、不伪造
    assert analysis.meta["degraded"] is False
    assert analysis.meta["silence"] is True
    assert analysis.text == ""
    assert analysis.segments == []
    assert analysis.meta["duration"] >= 0.9


def test_corrupt_audio_degrades_explicitly():
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    analysis = WhisperSpeechAdapter().analyze_detailed(b"this is not audio at all", "audio/wav")
    assert analysis.meta["degraded"] is True
    assert analysis.meta["degrade_reason"] != ""
    assert analysis.text == ""


def test_empty_input_raises():
    with pytest.raises(SdaValidationError):
        WhisperSpeechAdapter().analyze_detailed(b"")


def test_energy_precheck_detects_silence():
    from senta.evidence.speech import _SILENCE_RMS, _audio_probe

    rms, duration, error = _audio_probe(_silence_wav(1.0))
    assert error == ""
    assert rms is not None and rms < _SILENCE_RMS
    assert duration >= 0.9
    if _has_tts() and _has_engine():
        rms2, _, error2 = _audio_probe(_tts_wav("hello world this is a test"))
        assert error2 == ""
        assert rms2 is not None and rms2 > _SILENCE_RMS
    rms3, duration3, error3 = _audio_probe(b"not audio at all")
    assert rms3 is None and duration3 == 0.0
    assert error3 != ""


def test_unavailable_engine_degrades_explicitly(monkeypatch):
    monkeypatch.setattr(WhisperEngine, "available", lambda self: False)
    analysis = WhisperSpeechAdapter().analyze_detailed(_silence_wav(0.5))
    assert analysis.meta["degraded"] is True
    assert analysis.text == ""
    assert analysis.segments == []


# ---------- 4 Mock 与网关 ----------

def test_mock_speech_structured_output(mock_gateway):
    response = mock_gateway.speech_to_text(
        messages=[{"role": "user", "content": "转写"}],
        audio=["data:audio/wav;base64,AAAA"],
        json_schema=SpeechAnalysisResult.model_json_schema(),
        validator=SpeechAnalysisResult,
    )
    assert response.parsed is not None
    result = SpeechAnalysisResult.model_validate(response.parsed)
    assert len(result.segments) == 2
    assert result.segments[0].start < result.segments[1].start
    assert result.language == "zh"


def test_gateway_speech_adapter_parses(mock_gateway):
    adapter = GatewaySpeechAdapter(mock_gateway)
    analysis = adapter.analyze_detailed(_silence_wav(0.3))
    assert analysis.meta["engine"] == "gateway"
    assert analysis.meta["provider"] == "mock"
    assert len(analysis.segments) == 2
    assert "预算" in analysis.text


def test_gateway_unavailable_falls_back_to_local():
    class _DeadGateway:
        def speech_to_text(self, **kwargs):
            raise ModelUnavailableError("所有语音适配器均失败")

    adapter = GatewaySpeechAdapter(_DeadGateway())
    if not _has_engine():
        # 引擎也不可用时：双失败仍须显式降级
        analysis = adapter.analyze_detailed(_silence_wav(0.3))
        assert analysis.meta["degraded"] is True
        assert analysis.meta["degrade_reason"] != ""
        return
    analysis = adapter.analyze_detailed(_silence_wav(0.3))
    assert analysis.meta["degraded"] is True
    assert "语音适配器" in analysis.meta["degrade_reason"]


# ---------- 5 混合编排 ----------

def test_analyzer_local_is_backbone(mock_gateway):
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    analyzer = SpeechAnalyzer(gateway=mock_gateway)
    analysis = analyzer.analyze_detailed(_tts_wav("hello world this is a test"))
    assert analysis.meta["degraded"] is False
    assert analysis.meta["source"] == "speech-analyzer"
    assert "hello" in analysis.text.lower()  # 真实转写是主干
    # mock 网关文本仅留档对照，不并入（D-042）
    assert analysis.meta.get("gateway_mock") is True
    assert "预算" in analysis.meta.get("gateway_transcript", "")


def test_analyzer_double_failure_degrades(mock_gateway):
    engine = WhisperEngine(model_size="no-such-model-xyz")
    analyzer = SpeechAnalyzer(gateway=mock_gateway, engine=engine)
    analysis = analyzer.analyze_detailed(b"not audio")
    assert analysis.text == ""
    assert analysis.segments == []
    assert analysis.meta["degraded"] is True
    assert "mock" in analysis.meta["degrade_reason"]
    assert analysis.meta["gateway_error"] == ""


def test_analyzer_without_gateway():
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    analyzer = default_speech_analyzer(None)
    analysis = analyzer.analyze_detailed(_tts_wav("hello world this is a test"))
    assert analysis.meta["gateway"] is False
    assert analysis.meta["degraded"] is False
    assert "hello" in analysis.text.lower()


def test_analyzer_gateway_exception_does_not_block():
    class _BrokenGateway:
        def speech_to_text(self, **kwargs):
            raise RuntimeError("网关炸了")

    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    analyzer = SpeechAnalyzer(gateway=_BrokenGateway())
    analysis = analyzer.analyze_detailed(_tts_wav("hello world this is a test"))
    assert "网关炸了" in analysis.meta["gateway_error"]
    assert "hello" in analysis.text.lower()  # 本地结果不受影响


# ---------- 6 摄取 ----------

def test_audio_ingest(kernel, project, mock_gateway):
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    ingestor = EvidenceIngestor(kernel, gateway=mock_gateway)
    result = ingestor.ingest(
        project.project_id, _tts_wav("hello world this is a test"),
        "meeting.wav", "audio/wav", title="会议录音",
    )
    assert result["analysis"]["engine"] == "faster-whisper"
    assert result["analysis"]["degraded"] is False
    evidence = kernel.get_evidence(result["evidence_id"])
    assert str(evidence.kind) in ("audio", "EvidenceKind.AUDIO")
    assert evidence.extracted_text != ""
    assert len(evidence.regions) == 1
    assert evidence.regions[0].kind == "transcript"
    assert evidence.extraction_meta["language"] == "en"
    assert evidence.extraction_meta["diarization"] == "unsupported"
    assert len(evidence.extraction_meta["segments"]) >= 1
    assert len(result["fact_candidates"]) >= 1


def test_audio_ingest_degraded_no_fake_facts(kernel, project, mock_gateway, monkeypatch):
    monkeypatch.setattr(WhisperEngine, "available", lambda self: False)
    ingestor = EvidenceIngestor(kernel, gateway=mock_gateway)
    result = ingestor.ingest(project.project_id, _silence_wav(0.5), "x.wav", "audio/wav")
    assert result["analysis"]["degraded"] is True
    assert result["analysis"]["degrade_reason"] != ""
    evidence = kernel.get_evidence(result["evidence_id"])
    assert evidence.extracted_text == ""  # 不写占位文本，避免污染事实候选
    assert result["fact_candidates"] == []


def test_detect_kind_audio():
    from senta.evidence.document import detect_kind

    assert detect_kind("a.wav") == "audio"
    assert detect_kind("a.mp3") == "audio"
    assert detect_kind("a.m4a") == "audio"
    assert detect_kind("a.ogg") == "audio"


def test_mmss_and_region_helpers():
    assert _mmss(0) == "00:00"
    assert _mmss(65.4) == "01:05"
    region = transcript_region("你好世界", "whisper-speech")
    assert region.kind == "transcript"
    assert region.text == "你好世界"
    assert region.bbox == [0.0, 0.0, 1.0, 1.0]
    assert transcript_region("", "x").text is None


# ---------- 7 SQLite 隔离（F-09 回归） ----------

def test_sqlite_audio_evidence_roundtrip(tmp_path):
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    config = {
        "storage": {
            "backend": "sqlite",
            "db_url": f"sqlite:///{tmp_path / 'speech.db'}",
            "object_dir": str(tmp_path / "objects"),
        }
    }
    kernel = SdaKernel(config=config)
    ingestor = EvidenceIngestor(kernel)
    p1 = kernel.create_project("语音项目一")
    p2 = kernel.create_project("语音项目二")
    audio_raw = _tts_wav("hello world this is a test")
    r1 = ingestor.ingest(p1.project_id, audio_raw, "a.wav", "audio/wav")
    ingestor.ingest(p2.project_id, audio_raw, "b.wav", "audio/wav")
    assert len(kernel.list_evidence(p1.project_id)) == 1
    assert len(kernel.list_evidence(p2.project_id)) == 1
    evidence = kernel.get_evidence(r1["evidence_id"])
    assert evidence.extraction_meta["engine"] == "faster-whisper"
    assert evidence.extraction_meta["segments"][0]["end"] > 0
    # 删除项目级联清理证据
    kernel.delete_project(p2.project_id)
    assert kernel.list_evidence(p2.project_id) == []


# ---------- 8 API ----------

def test_api_upload_audio_evidence(kernel, project):
    if not _has_engine():
        pytest.skip("faster-whisper 引擎或模型不可用")
    from fastapi.testclient import TestClient

    from senta.api.app import create_app
    from senta.core.config import load_config

    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    client = TestClient(create_app(config))
    auth = {"X-API-Key": "test-key"}
    created = client.post("/v1/projects", json={"name": "语音 API 项目"}, headers=auth)
    project_id = created.json()["data"]["project_id"]
    resp = client.post(
        f"/v1/projects/{project_id}/evidence",
        files={"file": ("meeting.wav", _tts_wav("hello world this is a test"), "audio/wav")},
        headers=auth,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()["data"]
    assert body["analysis"]["engine"] == "faster-whisper"
    detail = client.get(f"/v1/evidence/{body['evidence_id']}", headers=auth)
    assert detail.status_code == 200
    evidence = detail.json()["data"]
    assert evidence["regions"][0]["kind"] == "transcript"
    assert evidence["extraction_meta"]["language"] == "en"
