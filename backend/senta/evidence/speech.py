"""SpeechAdapter：音频不只是"能转字"——保留时间段、文本、词级时间与说话人结构（SDA-EVID-003）。

三层装配与视觉对称（D-036 模式复用）：
- 引擎层：WhisperEngine 封装 faster-whisper（本地 CPU int8 推理，延迟加载）；
- 适配层：WhisperSpeechAdapter 取时间段/文本/词级时间戳结构化；
- 模型层：GatewaySpeechAdapter 经 ModelGateway 调 speech 能力（结构化校验 + 重试 + 降级）；
- 编排层：SpeechAnalyzer 混合：本地转写为唯一主干，网关为辅（失败记 meta.gateway_error 不阻塞）。

不变量：
- D-039 引擎延迟加载：未安装/模型未缓存 → 不可用，显式降级并记录原因，绝不静默；
- D-040 解码交给 PyAV：本模块不做格式转换，不可解析音频显式报错降级；
- D-041 说话人不伪造：引擎不支持 diarization 时 speaker=None，meta.diarization 如实记录；
- D-042 来源不混：本地成功则以本地为唯一转写主干，网关文本仅 meta 留档对照；
  mock 供应商结果永不充当转写主干（防止占位文本被当成真实证据提取）；
- D-043 语音不走缓存：音频内容不在缓存键（与视觉 D-037 同理）。
"""

from __future__ import annotations

import base64
import io
import math
import os
from pathlib import Path
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from senta.core.errors import ValidationError
from senta.domain.evidence import EvidenceRegion
from senta.evidence.schemas import SpeechAnalysisResult, SpeechSegmentSpec


# ---------------------------------------------------------------- 数据结构

@dataclass
class SpeechSegment:
    """单个转写段：时间（秒）+ 文本 + 说话人（引擎不支持时 None）+ 词级时间。"""

    start: float = 0.0
    end: float = 0.0
    text: str = ""
    speaker: str | None = None
    confidence: float = 0.0
    words: list[dict] = field(default_factory=list)


@dataclass
class SpeechAnalysis:
    """语音分析完整结果：时间段（含词级时间）+ 全文 + 元信息。"""

    segments: list[SpeechSegment] = field(default_factory=list)
    text: str = ""
    meta: dict = field(default_factory=dict)


class SpeechAdapter(ABC):
    name = "speech-abstract"

    @abstractmethod
    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]: ...

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> SpeechAnalysis:
        """默认实现：包一层 analyze；子类可覆盖以提供时间段/元信息。"""
        regions = self.analyze(raw, mime_type)
        text = "\n".join(r.text for r in regions if r.text)
        return SpeechAnalysis(
            segments=[], text=text, meta={"adapter": self.name},
        )


class RawOnlySpeechAdapter(SpeechAdapter):
    """语音被配置禁用：不解码/探测/加载引擎，不调用网关；摄取管线仍保存原件。"""

    name = "speech-raw-only"

    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]:
        return []

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> SpeechAnalysis:
        return SpeechAnalysis(
            segments=[], text="",
            meta={
                "adapter": self.name, "source": self.name, "engine": "none",
                "status": "unavailable", "available": False, "raw_only": True,
                "degraded": True, "degrade_reason": "语音分析已由配置禁用，仅保存原始音频",
                "reason": "speech_disabled_by_config", "local_enabled": False,
                "cloud_enabled": False, "gateway": False,
            },
        )


def _mmss(seconds: float) -> str:
    """秒 → mm:ss（演示/导出用）。"""
    total = max(0, int(round(seconds)))
    return f"{total // 60:02d}:{total % 60:02d}"


# 数字静音的能量阈值（线性 RMS）：低于该值视为无语音内容，不走模型推理
# （whisper 对纯零样本会进入解码死循环——程序层硬判断，不把稳定性交给模型）
_SILENCE_RMS = 0.002
# 能量预检的最大解码时长（秒）：长文件只扫前 30 秒，控制预检成本
_ENERGY_SCAN_SECONDS = 30.0


def _audio_probe(raw: bytes) -> tuple[float | None, float, str]:
    """解码探针：计算 RMS 能量、时长，并识别不可解析输入。

    返回 (rms, duration_seconds, error)；error 非空表示输入不可用
    （无法打开/无音频流/无有效帧）——调用方必须显式降级，不得进模型
    （不可解析输入进 whisper 会进入解码死循环——程序层硬判断）。
    优先用 PyAV（与 faster-whisper 同一解码器）；PyAV 未安装时，仅对标准
    无压缩 PCM WAV 使用标准库预检。其他格式仍明确返回不可解析，不伪造转写。
    """
    import array

    try:
        import av
    except ImportError:
        return _pcm_wave_probe(raw)

    try:
        with av.open(io.BytesIO(raw)) as container:
            streams = container.streams.audio
            if not streams:
                return None, 0.0, "音频无音频流"
            stream = streams[0]
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            limit = int(_ENERGY_SCAN_SECONDS * 16000)
            sum_squares = 0
            count = 0
            for frame in container.decode(stream):
                for resampled in resampler.resample(frame):
                    samples = array.array("h")
                    samples.frombytes(bytes(resampled.planes[0]))
                    for value in samples:
                        sum_squares += value * value
                    count += len(samples)
                    if count >= limit:
                        break
                if count >= limit:
                    break
            if count == 0:
                return None, 0.0, "音频无有效帧"
            return (sum_squares / count) ** 0.5 / 32768.0, count / 16000.0, ""
    except Exception as exc:
        return None, 0.0, f"音频不可解析: {exc}"


def _pcm_wave_probe(raw: bytes) -> tuple[float | None, float, str]:
    """仅用标准库探测无压缩 PCM WAV，供无 PyAV 的轻量部署安全降级。"""
    import array
    import sys
    import wave

    try:
        with wave.open(io.BytesIO(raw), "rb") as wav:
            if wav.getcomptype() != "NONE":
                return None, 0.0, "音频不可解析: WAV 不是无压缩 PCM"
            channels = wav.getnchannels()
            rate = wav.getframerate()
            width = wav.getsampwidth()
            frame_count = wav.getnframes()
            if channels <= 0 or rate <= 0 or frame_count <= 0:
                return None, 0.0, "音频无有效帧"
            if width not in (1, 2, 3, 4):
                return None, 0.0, f"音频不可解析: 不支持 {width * 8}-bit PCM WAV"

            duration = frame_count / rate
            scan_frames = min(frame_count, int(_ENERGY_SCAN_SECONDS * rate))
            payload = wav.readframes(scan_frames)
            sample_count = scan_frames * channels
            if not payload or sample_count <= 0:
                return None, 0.0, "音频无有效帧"

            if width == 1:
                samples = [value - 128 for value in payload]
                scale = 128.0
            elif width == 2:
                values = array.array("h")
                values.frombytes(payload)
                if sys.byteorder != "little":
                    values.byteswap()
                samples = values
                scale = 32768.0
            elif width == 3:
                samples = []
                for offset in range(0, len(payload), 3):
                    value = int.from_bytes(payload[offset:offset + 3], "little", signed=False)
                    samples.append(value - (1 << 24) if value & (1 << 23) else value)
                scale = float(1 << 23)
            else:
                values = array.array("i")
                values.frombytes(payload)
                if sys.byteorder != "little":
                    values.byteswap()
                samples = values
                scale = float(1 << 31)
            if not samples:
                return None, 0.0, "音频无有效帧"
            rms = (sum(value * value for value in samples) / len(samples)) ** 0.5 / scale
            return rms, duration, ""
    except Exception as exc:
        return None, 0.0, f"音频不可解析: {exc}"


# ---------------------------------------------------------------- 引擎

class WhisperEngine:
    """faster-whisper 本地引擎封装（D-039）。

    - 延迟加载：import 与模型加载都推迟到首次转写，装配期不付成本；
    - 可用性预检：import 检查 + 模型缓存检查（local_files_only，离线环境不触发下载）；
    - 模型缺失时加载失败 → 转写路径显式降级，错误信息含 HF_ENDPOINT 镜像提示。
    """

    def __init__(self, model_size: str = "", device: str = "cpu",
                 compute_type: str = "int8", download_root: str | None = None) -> None:
        self.model_size = model_size or os.environ.get("SENTA_WHISPER_MODEL", "tiny")
        self.device = device
        self.compute_type = compute_type
        self.download_root = download_root or os.environ.get("SENTA_WHISPER_MODEL_DIR") or None
        self._model = None
        self._lock = threading.Lock()
        self._unavailable_reason = ""

    # ---------- 可用性 ----------

    def installed(self) -> bool:
        """faster-whisper 是否可导入。"""
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            return False
        return True

    # faster-whisper 加载实际需要的权重/词表文件（不含 README 等无关文件）
    _REQUIRED_FILES = ("config.json", "model.bin")

    def _cached_snapshot_dir(self) -> Path | None:
        """定位本地已缓存的模型快照目录（不触发网络下载）。"""
        roots: list[Path] = []
        if self.download_root:
            roots.append(Path(self.download_root))
        hf_home = os.environ.get("HF_HOME")
        if hf_home:
            roots.append(Path(hf_home) / "hub")
        roots.append(Path.home() / ".cache" / "huggingface" / "hub")
        repo_dirname = "models--" + self.repo_id().replace("/", "--")
        for root in roots:
            candidate = root / repo_dirname / "snapshots"
            if not candidate.is_dir():
                continue
            snapshots = [s for s in sorted(candidate.iterdir(), reverse=True) if s.is_dir()]
            # 优先返回"推理必需文件齐备"的快照；都不齐备时返回最新快照，
            # 由available() 给出"缓存不完整 + 缺哪些文件"的具体原因。
            for snap in snapshots:
                if all((snap / f).exists() for f in self._REQUIRED_FILES):
                    return snap
            if snapshots:
                return snapshots[0]
        return None

    def available(self) -> bool:
        """引擎是否可用：依赖可导入且**推理所需文件**已缓存（不触发网络下载）。

        注意：不能用 snapshot_download(local_files_only=True) 的"全量快照完整"当判据——
        该 API 要求 README.md/.gitattributes 之类无关文件也在缓存里，而
        faster-whisper 预热只下载推理必需文件（config.json/model.bin/tokenizer.json/
        vocabulary.txt）。用全量判据会把"模型明明可用"误判为不可用，导致语音链路
        在已预热环境里仍永久降级。
        """
        self._unavailable_reason = ""
        if not self.installed():
            self._unavailable_reason = "未安装 faster-whisper（pip install faster-whisper）"
            return False
        snapshot = self._cached_snapshot_dir()
        if snapshot is None:
            self._unavailable_reason = (
                f"模型未缓存: {self.repo_id()}（首次使用需联网下载，"
                "国内网络可设置 HF_ENDPOINT=https://hf-mirror.com）"
            )
            return False
        missing = [f for f in self._REQUIRED_FILES if not (snapshot / f).exists()]
        if missing:
            self._unavailable_reason = (
                f"模型缓存不完整: {self.repo_id()} 缺 {', '.join(missing)}"
                "（首次使用需联网下载，国内网络可设置 HF_ENDPOINT=https://hf-mirror.com）"
            )
            return False
        return True

    def unavailable_reason(self) -> str:
        return self._unavailable_reason

    def repo_id(self) -> str:
        return f"Systran/faster-whisper-{self.model_size}"

    def version(self) -> str:
        try:
            import faster_whisper

            return getattr(faster_whisper, "__version__", "")
        except ImportError:
            return ""

    # ---------- 加载 ----------

    def load(self):
        """加载（并缓存）模型；失败抛 ValidationError（调用方显式降级）。"""
        with self._lock:
            if self._model is not None:
                return self._model
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise ValidationError(
                    f"未安装 faster-whisper: {exc}（pip install faster-whisper）"
                ) from exc
            try:
                self._model = WhisperModel(
                    self.model_size, device=self.device,
                    compute_type=self.compute_type, download_root=self.download_root,
                )
            except Exception as exc:
                raise ValidationError(
                    f"语音模型加载失败（{self.repo_id()}）: {exc}"
                    "（国内网络可设置 HF_ENDPOINT=https://hf-mirror.com）"
                ) from exc
            return self._model


# ---------------------------------------------------------------- 本地引擎适配器

_SHARED_ENGINE: WhisperEngine | None = None
_SHARED_ENGINE_LOCK = threading.Lock()


def shared_engine() -> WhisperEngine:
    """进程级共享引擎单例：模型只加载一次（ctranslate2 同进程重复加载会累积资源）。"""
    global _SHARED_ENGINE
    with _SHARED_ENGINE_LOCK:
        if _SHARED_ENGINE is None:
            _SHARED_ENGINE = WhisperEngine()
        return _SHARED_ENGINE


class WhisperSpeechAdapter(SpeechAdapter):
    """faster-whisper 转写：时间段 + 文本 + 词级时间戳（D-039/D-040/D-041）。

    语言默认自动探测（info.language + language_probability 记入 meta）；
    可经 engine 外语言参数或构造参数 language 显式指定。
    默认使用进程级共享引擎（模型只加载一次）；测试可注入独立引擎。
    """

    name = "whisper-speech"

    def __init__(self, engine: WhisperEngine | None = None, language: str | None = None) -> None:
        self.engine = engine or shared_engine()
        self.language = language or os.environ.get("SENTA_WHISPER_LANG") or None

    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]:
        return self.analyze_detailed(raw, mime_type).regions

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> SpeechAnalysis:
        if not raw:
            raise ValidationError("语音输入为空（raw 不可为空）")
        if not self.engine.available():
            return self._degraded(self.engine.unavailable_reason())
        rms, duration, probe_error = _audio_probe(raw)
        if probe_error:
            # 不可解析输入：显式降级，不进模型（D-040）
            return self._degraded(probe_error)
        if rms is not None and rms < _SILENCE_RMS:
            # 数字静音：无语音内容，不走模型推理（D-040 的程序层硬判断）
            return SpeechAnalysis(
                segments=[],
                text="",
                meta={
                    "adapter": self.name,
                    "engine": "faster-whisper",
                    "model": self.engine.repo_id(),
                    "duration": round(duration, 3),
                    "segments": [],
                    "speakers": 0,
                    "diarization": "unsupported",
                    "silence": True,
                    "degraded": False,
                },
            )
        try:
            model = self.engine.load()
            # 不开 vad_filter：silero VAD 需联网下载模型，违背离线确定性原则；
            # 静音输入按空/幻觉段结果如实返回（测试锁定不崩溃），不伪造语音内容。
            segments, info = model.transcribe(
                io.BytesIO(raw),
                language=self.language,
                word_timestamps=True,
                beam_size=1,
            )
            collected = list(segments)  # 生成器在此真正执行推理
        except ValidationError:
            raise
        except Exception as exc:
            # 音频不可解析/推理失败：显式降级，不静默（D-040）
            return self._degraded(f"转写失败: {exc}")
        segs: list[SpeechSegment] = []
        for seg in collected:
            confidence = 0.0
            avg = getattr(seg, "avg_logprob", None)
            if avg is not None:
                confidence = round(min(1.0, max(0.0, math.exp(avg))), 4)
            words = [
                {
                    "start": round(float(w.start), 3),
                    "end": round(float(w.end), 3),
                    "word": str(w.word),
                }
                for w in (getattr(seg, "words", None) or [])
            ]
            segs.append(
                SpeechSegment(
                    start=round(float(seg.start), 3),
                    end=round(float(seg.end), 3),
                    text=str(seg.text).strip(),
                    speaker=None,  # 引擎不支持说话人分离，不伪造（D-041）
                    confidence=confidence,
                    words=words,
                )
            )
        text = "\n".join(s.text for s in segs if s.text)
        return SpeechAnalysis(
            segments=segs,
            text=text,
            meta=self._meta(segs, info),
        )

    def _meta(self, segs: list[SpeechSegment], info) -> dict:
        duration = float(getattr(info, "duration", 0.0) or 0.0)
        return {
            "adapter": self.name,
            "engine": "faster-whisper",
            "engine_version": self.engine.version(),
            "model": self.engine.repo_id(),
            "language": str(getattr(info, "language", "") or ""),
            "language_probability": round(
                float(getattr(info, "language_probability", 0.0) or 0.0), 4
            ),
            "duration": round(duration, 3),
            "segments": [self._segment_dict(s) for s in segs],
            "speakers": 0,
            "diarization": "unsupported",  # 引擎不提供说话人分离，如实记录（D-041）
            "words": sum(len(s.words) for s in segs),
            "degraded": False,
        }

    @staticmethod
    def _segment_dict(seg: SpeechSegment) -> dict:
        return {
            "start": seg.start,
            "end": seg.end,
            "text": seg.text,
            "speaker": seg.speaker,
            "confidence": seg.confidence,
            "words": seg.words,
        }

    def _degraded(self, reason: str) -> SpeechAnalysis:
        return SpeechAnalysis(
            segments=[],
            text="",
            meta={
                "adapter": self.name,
                "engine": "faster-whisper",
                "model": self.engine.repo_id(),
                "degraded": True,
                "degrade_reason": reason,
                "segments": [],
                "diarization": "unsupported",
            },
        )


# ---------------------------------------------------------------- 网关适配器

class GatewaySpeechAdapter(SpeechAdapter):
    """经 ModelGateway 调用 speech 能力（供应商不可见）。

    结构化输出：segments 过 SpeechAnalysisResult 校验；校验失败重试一次；
    网关不可用/模型缺失 → 降级本地引擎（原因写 meta，不静默）。
    语音不走缓存（D-043）：音频内容不在缓存键。
    """

    name = "gateway-speech"

    def __init__(self, gateway, local: WhisperSpeechAdapter | None = None) -> None:
        self.gateway = gateway
        self._local = local or WhisperSpeechAdapter()

    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]:
        return self.analyze_detailed(raw, mime_type).regions

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> SpeechAnalysis:
        if self.gateway is None:
            return self._degraded(raw, "未装配 ModelGateway")
        data_url = f"data:{mime_type or 'audio/wav'};base64,{base64.b64encode(raw).decode('ascii')}"
        from senta.core.errors import ModelUnavailableError

        try:
            response = self.gateway.speech_to_text(
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是语音转写模型。只输出 JSON：{segments:[{start,end,text,speaker,"
                            "confidence,words:[{start,end,word}]}],language}。时间单位秒；"
                            "speaker 无法区分时留空；words 可省略。保守：听不清的段不要猜。"
                        ),
                    },
                    {
                        "role": "user",
                        "content": "转写这段音频，输出时间段与文本，JSON 格式。",
                    },
                ],
                audio=[data_url],
                json_schema=SpeechAnalysisResult.model_json_schema(),
                validator=SpeechAnalysisResult,
                max_retries=1,
                degrade_to=lambda: {
                    "segments": [
                        WhisperSpeechAdapter._segment_dict(s)
                        for s in self._local.analyze_detailed(raw, mime_type).segments
                    ]
                },
            )
        except ModelUnavailableError as exc:
            return self._degraded(raw, str(exc))
        return self._from_response(response)

    def _from_response(self, response) -> SpeechAnalysis:
        parsed = response.parsed or {}
        segs: list[SpeechSegment] = []
        for spec_data in parsed.get("segments", []):
            spec = SpeechSegmentSpec.model_validate(spec_data)
            segs.append(
                SpeechSegment(
                    start=round(spec.start, 3),
                    end=round(spec.end, 3),
                    text=spec.text.strip(),
                    speaker=spec.speaker or None,
                    confidence=spec.confidence,
                    words=[w.model_dump(mode="json") for w in spec.words],
                )
            )
        text = "\n".join(s.text for s in segs if s.text)
        return SpeechAnalysis(
            segments=segs,
            text=text,
            meta={
                "adapter": self.name,
                "engine": "gateway",
                "model": response.model,
                "provider": response.provider,
                "language": parsed.get("language", ""),
                "segments": [WhisperSpeechAdapter._segment_dict(s) for s in segs],
                "diarization": "unsupported",
                "degraded": response.degraded,
            },
        )

    def _degraded(self, raw: bytes, reason: str) -> SpeechAnalysis:
        local = self._local.analyze_detailed(raw)
        meta = dict(local.meta)
        meta.update({
            "adapter": self.name,
            "engine": "gateway",
            "degraded": True,
            "degrade_reason": reason,
        })
        return SpeechAnalysis(segments=local.segments, text=local.text, meta=meta)


# ---------------------------------------------------------------- 混合编排

class SpeechAnalyzer(SpeechAdapter):
    """混合编排：本地引擎转写为唯一主干，网关为辅（D-042）。

    合并规则：
    - 本地成功 → 转写主干用本地；网关结果仅在 meta.gateway_transcript 留档对照；
    - 本地失败（引擎不可用/音频损坏）→ 网关成功且非 mock 供应商时，网关结果为
      主干并标 meta.source=gateway；mock 占位结果永不充当主干（防伪造证据文本）；
    - 两者皆失败 → 空转写 + degraded=True，原因链写入 meta（绝不静默）。
    """

    name = "speech-analyzer"

    def __init__(self, gateway=None, engine: WhisperEngine | None = None) -> None:
        self.local = WhisperSpeechAdapter(engine=engine)
        self.gateway = GatewaySpeechAdapter(gateway) if gateway is not None else None

    def analyze(self, raw: bytes, mime_type: str = "") -> list[EvidenceRegion]:
        return self.analyze_detailed(raw, mime_type).regions

    def analyze_detailed(self, raw: bytes, mime_type: str = "") -> SpeechAnalysis:
        try:
            local_analysis = self.local.analyze_detailed(raw, mime_type)
        except ValidationError as exc:
            local_analysis = SpeechAnalysis(
                segments=[], text="",
                meta={"degraded": True, "degrade_reason": str(exc)},
            )
        gateway_analysis: SpeechAnalysis | None = None
        gateway_error = ""
        if self.gateway is not None:
            try:
                gateway_analysis = self.gateway.analyze_detailed(raw, mime_type)
            except Exception as exc:  # 模型层失败不阻塞本地结果
                gateway_error = str(exc)
        meta = dict(local_analysis.meta)
        meta.update({
            "gateway": self.gateway is not None,
            "gateway_error": gateway_error,
            "source": self.name,
        })
        if not local_analysis.meta.get("degraded"):
            # 本地成功：唯一主干；网关仅留档（D-042）
            if gateway_analysis is not None and not gateway_analysis.meta.get("degraded"):
                gateway_mock = gateway_analysis.meta.get("provider") == "mock"
                if gateway_analysis.text and gateway_analysis.text != local_analysis.text:
                    meta["gateway_transcript"] = gateway_analysis.text
                meta["gateway_mock"] = gateway_mock
            return SpeechAnalysis(
                segments=local_analysis.segments, text=local_analysis.text, meta=meta,
            )
        # 本地失败：尝试网关（非 mock）兜底
        if (
            gateway_analysis is not None
            and not gateway_analysis.meta.get("degraded")
            and gateway_analysis.meta.get("provider") != "mock"
        ):
            meta["source"] = self.gateway.name if self.gateway else self.name
            meta["gateway_mock"] = False
            return SpeechAnalysis(
                segments=gateway_analysis.segments, text=gateway_analysis.text, meta=meta,
            )
        # 双失败：空转写 + 显式降级
        return self._double_failure(local_analysis, gateway_analysis, gateway_error, meta)

    def _double_failure(
        self,
        local_analysis: SpeechAnalysis,
        gateway_analysis: SpeechAnalysis | None,
        gateway_error: str,
        meta: dict,
    ) -> SpeechAnalysis:
        """本地与网关皆不可用：空转写 + 原因链，绝不静默（D-042）。"""
        reasons = [local_analysis.meta.get("degrade_reason", "")]
        if gateway_analysis is not None and gateway_analysis.meta.get("degraded"):
            reasons.append(gateway_analysis.meta.get("degrade_reason", ""))
        if gateway_error:
            reasons.append(gateway_error)
        if gateway_analysis is not None and gateway_analysis.meta.get("provider") == "mock":
            reasons.append("网关仅有 mock 占位转写，不作为证据主干")
        meta["degraded"] = True
        meta["degrade_reason"] = "；".join(r for r in reasons if r) or "转写不可用"
        return SpeechAnalysis(segments=[], text="", meta=meta)


def default_speech_analyzer(gateway=None) -> SpeechAnalyzer:
    """摄取/API 默认语音装配：本地 whisper + 网关语音（如有）混合。"""
    return SpeechAnalyzer(gateway=gateway)


# ---------------------------------------------------------------- 区域映射

def transcript_region(text: str, source: str) -> EvidenceRegion:
    """音频证据的区域映射：单个 transcript 区域（时间段细节在 extraction_meta，不滥用 bbox）。"""
    return EvidenceRegion(
        region_id="transcript",
        kind="transcript",
        bbox=[0.0, 0.0, 1.0, 1.0],
        text=text or None,
        source=source,
    )
