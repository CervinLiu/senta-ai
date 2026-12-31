"""语音通道路由（1.0.17 SDA-VOICE-001；2.0.0 SDA-VOICE-002 增区域过滤）：VoiceRouter。

双通道（需求文档第四节口径）：
    本地通道：低延迟、隐私、基础转写
    云端通道：模糊语音纠正、专有名词恢复、复杂语言混合

路由只看语言、质量信号与区域（route(region=...)），不写死任何供应商——
通道与 provider 的绑定来自配置/注册表，豆包（大陆/港澳台）、Gemini（海外）、
腾讯云、阿里云、本地 faster-whisper 对上层是同一协议。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterator

from senta.voice.pipeline import SpeechProvider, StreamingSpeechProvider, TranscriptResult


@dataclass
class ChannelConfig:
    """一个语音通道的配置与能力声明。"""

    name: str                       # local | cloud-<provider>
    kind: str = "local"             # local | cloud
    provider: SpeechProvider | None = None
    streaming_provider: StreamingSpeechProvider | None = None
    languages: tuple[str, ...] = ("zh", "ja", "en", "zh-en")
    supports_fuzzy: bool = False            # 模糊发音纠正
    supports_proper_nouns: bool = False     # 专有名词恢复
    supports_mixed: bool = False            # 复杂语言混合
    # 区域覆盖（2.0.0 SDA-VOICE-002）：空 = 不限区域；非空时 route(region=...)
    # 按 Region 值过滤（mainland_cn / hong_kong_macau_tw / oversea）
    regions: tuple[str, ...] = ()


@dataclass
class RouteDecision:
    channel: ChannelConfig | None
    reason: str = ""
    fallback_used: bool = False


class VoiceRouter:
    """语言 + 质量信号 → 通道。本地优先（低延迟/隐私），
    质量信号不满足时升云端；无可用通道时明确降级，不静默。

    区域过滤（2.0.0 SDA-VOICE-002）：route(region=...) 传入已解析区域
    （Region 值或空串）；非空时云端候选按 ChannelConfig.regions 过滤，
    空 regions = 不限区域（网关中立骨架兜底）。区域无匹配云端 → 记入
    reason 显式降级，不猜、不静默。
    """

    def __init__(self, channels: list[ChannelConfig] | None = None) -> None:
        self._channels = list(channels or [])

    def register(self, channel: ChannelConfig) -> None:
        self._channels.append(channel)

    def route(self, language: str, *, fuzzy: bool = False,
              proper_nouns: bool = False, mixed: bool = False,
              region: str = "") -> RouteDecision:
        wanted_lang = language or "unknown"
        local = next((c for c in self._channels if c.kind == "local"), None)
        clouds = [c for c in self._channels if c.kind == "cloud"]
        region_note = ""
        if region:
            clouds = [c for c in clouds if not c.regions or region in c.regions]
            if not clouds:
                region_note = f"区域 {region} 无匹配云供应商"

        def supports(channel: ChannelConfig | None) -> bool:
            if channel is None:
                return False
            if wanted_lang != "unknown" and wanted_lang not in channel.languages:
                return False
            if fuzzy and not channel.supports_fuzzy:
                return False
            if proper_nouns and not channel.supports_proper_nouns:
                return False
            if mixed and not channel.supports_mixed:
                return False
            return True

        if supports(local):
            return RouteDecision(local, "本地通道满足语言与质量要求（低延迟/隐私优先）")
        cloud = next((c for c in clouds if supports(c)), None)
        if cloud is not None:
            return RouteDecision(cloud, "本地通道不满足质量信号：升云端通道",
                                 fallback_used=True)
        if local is not None:
            reason = "无满足质量信号的通道：本地基础转写降级"
            if region_note:
                reason = f"{region_note}：{reason}"
            return RouteDecision(local, reason, fallback_used=True)
        return RouteDecision(None, region_note or
                             "无可用语音通道：需配置 provider（协议预留）")

    def stream(self, language: str, audio: bytes, *, fuzzy: bool = False,
               proper_nouns: bool = False, mixed: bool = False,
               region: str = ""
               ) -> tuple[RouteDecision, Iterator[TranscriptResult]]:
        decision = self.route(language, fuzzy=fuzzy, proper_nouns=proper_nouns,
                              mixed=mixed, region=region)
        if decision.channel is None or decision.channel.streaming_provider is None:
            empty: Iterator[TranscriptResult] = iter(())
            return decision, empty
        return decision, decision.channel.streaming_provider.stream_transcribe(
            audio, language=language)
