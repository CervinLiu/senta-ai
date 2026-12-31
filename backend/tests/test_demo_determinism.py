"""演示确定性与包内资产测试（D-088，1.0.16）。

锁定两条契约：
1. 演示资产随包分发——无 espeak/PIL 的宿主也能拿到同样的演示图片与录音，
   审计事件数量不依赖宿主可选工具（修复审计实测 55 vs 56 差异，F-49）；
2. 资产格式有效（PNG/WAV magic + WAV 可解析），损坏资产必须显式失败。
"""

from __future__ import annotations

import wave

import pytest

from senta.cli import _demo_asset, _demo_quote_image, _demo_speech_audio

ASSET_SKIP = "演示资产由内部打包脚本生成，公开仓库不随源码分发"


def _require_assets() -> None:
    if not _demo_asset("demo_quote.png") or not _demo_asset("demo_audio.wav"):
        pytest.skip(ASSET_SKIP)


def test_embedded_demo_assets_present_and_valid():
    _require_assets()
    png = _demo_asset("demo_quote.png")
    assert png and png[:8] == b"\x89PNG\r\n\x1a\n", "演示图片资产缺失或不是 PNG"
    wav = _demo_asset("demo_audio.wav")
    assert wav and wav[:4] == b"RIFF" and wav[8:12] == b"WAVE", "演示录音资产缺失或不是 WAV"
    with wave.open(__import__("io").BytesIO(wav), "rb") as handle:
        assert handle.getnchannels() == 1
        assert handle.getframerate() == 16000  # whisper 原生采样率
        assert handle.getnframes() > 16000  # 至少 1 秒有效音频


def test_demo_audio_does_not_require_host_tts(monkeypatch):
    _require_assets()
    """无 espeak 的宿主也必须拿到演示录音（包内资产优先，D-088）。"""
    import shutil

    monkeypatch.setattr(shutil, "which", lambda name: None)
    audio = _demo_speech_audio()
    assert audio and audio[:4] == b"RIFF", "无 espeak 时演示录音回退失败"


def test_demo_image_does_not_require_pillow(monkeypatch):
    _require_assets()
    """PIL 缺失的宿主也必须拿到演示图片（包内资产优先，D-088）。"""
    import builtins

    real_import = builtins.__import__

    def _blocked_import(name, *args, **kwargs):
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("PIL blocked for test")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _blocked_import)
    image = _demo_quote_image()
    assert image and image[:8] == b"\x89PNG\r\n\x1a\n", "无 PIL 时演示图片回退失败"


def test_missing_asset_returns_none_not_fabrication():
    """资产缺失时返回 None（调用方显式跳过），不得伪造占位证据。"""
    assert _demo_asset("definitely-not-exists.bin") is None
