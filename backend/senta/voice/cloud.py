"""云端语音供应商适配（2.0.0，SDA-VOICE-002）：豆包（火山）+ Gemini 双通道。

定位与诚实口径（写进最终报告的同款）：
- 协议级接入：httpx 直调 REST + 适配器内自实现请求签名（零新增 SDK 依赖）。
  火山 V4 签名为自实现，字节级一致性以真实账号联调为准——本轮不宣称
  "原生语音已完成"，只写"协议级适配 + MockTransport 全覆盖"。
- 本轮无真实供应商联调数据，测试全部走 httpx.MockTransport（成功结构化 /
  schema 不符 / 超时 / 401 四类用例）；联调接入点 = 密钥注入后自动生效，
  无代码开关。
- 降级语义对齐存量口径（GatewayVoiceProvider / WhisperVoiceProvider）：
  任何失败 → TranscriptResult(segments=[{"degrade_reason": ...}])，
  绝不抛异常、绝不静默空串；失败原因经 senta.auth.redaction 脱敏后落值。
- 密钥只经配置/环境变量注入，禁止进日志与审计（复用 redact 出口）。
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import time
import uuid

import httpx

from senta.auth.redaction import redact
from senta.evidence.schemas import SpeechAnalysisResult
from senta.voice.pipeline import TranscriptResult

DEFAULT_DOUBAO_ENDPOINT = "https://openspeech.bytedance.com"
DEFAULT_DOUBAO_RESOURCE_ID = "volc.bigasr.auc"
DEFAULT_GEMINI_ENDPOINT = "https://generativelanguage.googleapis.com"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"

# 豆包轮询语义：code==0 完成；2000/2001 处理中（继续轮询）；其余按失败降级
_DOUBAO_PROCESSING_CODES = frozenset({2000, 2001})

_GEMINI_PROMPT = (
    "你是语音转写模型。转写这段音频，只输出 JSON："
    "{segments:[{start,end,text,speaker,confidence}],language}。"
    "时间单位秒；保守：听不清的段不要猜，confidence 如实给低分。"
)


def _b64_audio(audio: bytes) -> str:
    return base64.b64encode(audio).decode("ascii")


def _degrade(provider: str, language: str, reason: object) -> TranscriptResult:
    """统一降级出口：绝不抛错、绝不静默空串；原因脱敏后进 segments。"""
    return TranscriptResult(
        text="", language=language, confidence=0.0,
        provider=provider, channel="cloud",
        segments=[{"degrade_reason": redact(str(reason))}],
    )


def _utc_date(timestamp: str) -> str:
    return datetime.datetime.fromtimestamp(
        int(timestamp), tz=datetime.timezone.utc).strftime("%Y%m%d")


def _v4_signature(*, method: str, path: str, query: str, headers: dict[str, str],
                  payload_hash: str, timestamp: str, secret: str,
                  service: str, credential_id: str) -> str:
    """HMAC-SHA256 V4 风格请求签名（自实现，约 40 行 + 测试）。

    结构：CanonicalRequest → StringToSign → 三级 HMAC 派生签名密钥。
    Credential 只放非密标识（app_id），密钥本体不进 Authorization 明文段。
    自实现边界：真实火山侧字节级一致性留待联调期账号验证（模块 docstring）。
    """
    lowered = {k.lower(): str(v) for k, v in headers.items()}
    signed_names = sorted(lowered)
    canonical_headers = "".join(f"{n}:{lowered[n]}\n" for n in signed_names)
    signed_headers = ";".join(signed_names)
    canonical_request = "\n".join([
        method.upper(), path, query, canonical_headers, signed_headers, payload_hash,
    ])
    date = _utc_date(timestamp)
    credential_scope = f"{service}/{date}/request"
    string_to_sign = "\n".join([
        "HMAC-SHA256", timestamp, credential_scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])
    k_date = hmac.new(secret.encode("utf-8"), date.encode("utf-8"),
                      hashlib.sha256).digest()
    k_service = hmac.new(k_date, service.encode("utf-8"), hashlib.sha256).digest()
    k_signing = hmac.new(k_service, b"request", hashlib.sha256).digest()
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"),
                         hashlib.sha256).hexdigest()
    return (f"HMAC-SHA256 Credential={credential_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}")


class DoubaoVoiceProvider:
    """豆包（火山引擎）录音文件识别 REST 适配（SpeechProvider 协议）。

    流程：提交（POST /api/v1/auc）→ 轮询（POST /api/v1/auc/query）→
    解析 utterances 为 TranscriptResult（segments 结构与
    GatewayVoiceProvider 一致：start/end/text/confidence/words）。
    """

    name = "doubao"
    channel = "cloud"

    def __init__(self, *, app_id: str, access_token: str, cluster: str = "",
                 endpoint: str = DEFAULT_DOUBAO_ENDPOINT,
                 resource_id: str = DEFAULT_DOUBAO_RESOURCE_ID,
                 timeout: float = 120.0, max_polls: int = 30,
                 poll_interval: float = 2.0,
                 transport: httpx.BaseTransport | None = None,
                 sleeper=time.sleep) -> None:
        self._app_id = app_id
        self._access_token = access_token
        self._cluster = cluster
        self._endpoint = endpoint.rstrip("/")
        self._resource_id = resource_id
        self._timeout = timeout
        self._max_polls = max_polls
        self._poll_interval = poll_interval
        self._transport = transport
        self._sleep = sleeper
        self._client: httpx.Client | None = None

    # ---------- 传输层 ----------

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self._timeout,
                                        transport=self._transport)
        return self._client

    def _post(self, path: str, body: bytes, request_id: str) -> dict:
        payload_hash = hashlib.sha256(body).hexdigest()
        base_headers = {
            "X-Api-App-Key": self._app_id,
            "X-Api-Access-Key": self._access_token,
            "X-Api-Resource-Id": self._resource_id,
            "X-Api-Request-Id": request_id,
            "X-Api-Sequence": "-1",
        }
        if self._cluster:
            base_headers["X-Api-Cluster"] = self._cluster
        timestamp = str(int(time.time()))
        base_headers["Authorization"] = _v4_signature(
            method="POST", path=path, query="", headers=base_headers,
            payload_hash=payload_hash, timestamp=timestamp,
            secret=self._access_token, service="openspeech",
            credential_id=self._app_id,
        )
        response = self._http().post(
            f"{self._endpoint}{path}", content=body,
            headers={**base_headers, "Content-Type": "application/json"},
        )
        return response.json()

    # ---------- 协议层 ----------

    def transcribe(self, audio: bytes, language: str = "") -> TranscriptResult:
        request_id = uuid.uuid4().hex
        try:
            submit = self._post("/api/v1/auc", json.dumps({
                "user": {"uid": self._app_id},
                "audio": {"data": _b64_audio(audio), "format": "wav",
                          "codec": "raw", "rate": 16000},
                "request": {"model_name": "bigmodel", "enable_itn": True,
                            "enable_punc": True, "enable_diar": False},
            }).encode("utf-8"), request_id)
            if submit.get("code") != 0:
                return _degrade(self.name, language,
                                f"豆包提交失败: code={submit.get('code')} "
                                f"message={submit.get('message')}")
            for attempt in range(self._max_polls):
                if attempt:
                    self._sleep(self._poll_interval)
                query = self._post("/api/v1/auc/query", b"{}", request_id)
                code = query.get("code")
                if code == 0:
                    data = query.get("data") or {}
                    result = data.get("result")
                    if result is None:
                        return _degrade(self.name, language,
                                        "豆包查询完成但无 result 字段")
                    return self._parse(result, language)
                if code in _DOUBAO_PROCESSING_CODES:
                    continue
                return _degrade(self.name, language,
                                f"豆包查询失败: code={code} "
                                f"message={query.get('message')}")
            return _degrade(self.name, language,
                            f"豆包轮询超时（{self._max_polls} 次内未完成）")
        except Exception as exc:  # 降级语义：绝不抛错
            return _degrade(self.name, language,
                            f"豆包语音通道异常: {type(exc).__name__}: {exc}")

    @staticmethod
    def _parse(result: list, language: str) -> TranscriptResult:
        segments: list[dict] = []
        for utt in result or []:
            words = [
                {
                    "text": str(w.get("text", "")),
                    "start": round(float(w.get("start_time", 0)) / 1000, 3),
                    "end": round(float(w.get("end_time", 0)) / 1000, 3),
                    "confidence": float(w.get("confidence", 0.0)),
                }
                for w in (utt.get("words") or [])
            ]
            # 段级置信度：utterance 直给优先；缺失时取词级均值（豆包真实载荷
            # 置信度在词级），都缺 → 0.0（不猜）
            if "confidence" in utt:
                seg_confidence = float(utt.get("confidence", 0.0))
            else:
                word_confidences = [w["confidence"] for w in words
                                    if w["confidence"] > 0]
                seg_confidence = (round(sum(word_confidences)
                                        / len(word_confidences), 4)
                                  if word_confidences else 0.0)
            segments.append({
                "start": round(float(utt.get("start_time", 0)) / 1000, 3),
                "end": round(float(utt.get("end_time", 0)) / 1000, 3),
                "text": str(utt.get("text", "")),
                "speaker": utt.get("speaker") or None,
                "confidence": seg_confidence,
                "words": words,
            })
        confidences = [s["confidence"] for s in segments if s["confidence"] > 0]
        confidence = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
        return TranscriptResult(
            text="".join(s["text"] for s in segments),
            language=language,
            confidence=confidence,
            segments=segments,
            provider="doubao",
            channel="cloud",
        )


class GeminiVoiceProvider:
    """Google Gemini generateContent 音频输入适配（SpeechProvider 协议）。

    结构化输出收敛到 SpeechAnalysisResult schema（与 GatewayVoiceProvider
    同款校验；schema 不符 → 显式降级不静默）。密钥走 x-goog-api-key 头，
    不进 URL 查询串（防异常消息外泄）。
    """

    name = "gemini"
    channel = "cloud"

    def __init__(self, *, api_key: str, model: str = DEFAULT_GEMINI_MODEL,
                 endpoint: str = DEFAULT_GEMINI_ENDPOINT,
                 timeout: float = 120.0,
                 transport: httpx.BaseTransport | None = None) -> None:
        self._api_key = api_key
        self._model = model
        self._endpoint = endpoint.rstrip("/")
        self._timeout = timeout
        self._transport = transport
        self._client: httpx.Client | None = None

    def _http(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self._timeout,
                                        transport=self._transport)
        return self._client

    def transcribe(self, audio: bytes, language: str = "") -> TranscriptResult:
        try:
            response = self._generate(audio, language)
        except Exception as exc:  # 降级语义：绝不抛错
            return _degrade(self.name, language,
                            f"Gemini 语音通道异常: {type(exc).__name__}: {exc}")
        feedback = response.get("promptFeedback") or {}
        if feedback.get("blockReason"):
            return _degrade(self.name, language,
                            f"Gemini 安全拦截: {feedback['blockReason']}")
        try:
            parts = response["candidates"][0]["content"]["parts"]
            raw_json = next(p["text"] for p in parts if "text" in p)
            analysis = SpeechAnalysisResult.model_validate(json.loads(raw_json))
        except Exception as exc:
            return _degrade(self.name, language,
                            f"Gemini 结构化输出校验失败: {type(exc).__name__}")
        segments = [
            {
                "start": round(float(s.start), 3),
                "end": round(float(s.end), 3),
                "text": str(s.text),
                "speaker": s.speaker or None,
                "confidence": float(s.confidence),
                "words": [dict(w) for w in (s.words or [])],
            }
            for s in analysis.segments
        ]
        confidences = [s["confidence"] for s in segments if s["confidence"] > 0]
        confidence = round(sum(confidences) / len(confidences), 4) if confidences else 0.0
        return TranscriptResult(
            text="".join(s["text"] for s in segments),
            language=analysis.language or language,
            confidence=confidence,
            segments=segments,
            provider=self.name,
            channel=self.channel,
        )

    def _generate(self, audio: bytes, language: str) -> dict:
        prompt = _GEMINI_PROMPT
        if language:
            prompt += f" 音频语言提示：{language}。"
        body = {
            "contents": [{"role": "user", "parts": [
                {"inline_data": {"mime_type": "audio/wav",
                                 "data": _b64_audio(audio)}},
                {"text": prompt},
            ]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": SpeechAnalysisResult.model_json_schema(),
            },
        }
        response = self._http().post(
            f"{self._endpoint}/v1beta/models/{self._model}:generateContent",
            json=body,
            headers={"x-goog-api-key": self._api_key},
        )
        response.raise_for_status()
        return response.json()
