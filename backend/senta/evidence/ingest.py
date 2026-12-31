"""证据摄取管线（SDA-EVID-004/005）：文件 → EvidenceObject → 分类 → 用户确认。

- 原文进对象存储（绝不因摘要删除）；
- 文本类走 DocumentAdapter；图片走 VisionAnalyzer（OCR + 视觉模型混合结构化）；
  音频走 SpeechAnalyzer（whisper 本地转写 + 网关语音混合，时间段/词级时间结构化）；
- 提取结果生成事实候选（五类标记），分类后需用户确认才进入决策上下文。
- 转写/识别不可用时 extracted_text 留空、原因写 extraction_meta.degrade_reason，
  不写占位文本冒充提取结果（占位文本会污染事实候选）。
"""

from __future__ import annotations

from senta.domain.context import Fact, StatementKind
from senta.domain.evidence import EvidenceKind, EvidenceStatus
from senta.evidence.document import detect_kind, extract_text
from senta.evidence.speech import SpeechAnalysis, default_speech_analyzer, transcript_region
from senta.evidence.vision import VisionAnalysis, VisionAdapter, default_vision_analyzer
from senta.injection import InjectionPolicy, TrustLevel
from senta.kernel import SdaKernel

_KIND_MAP = {
    "text": EvidenceKind.TEXT,
    "markdown": EvidenceKind.TEXT,
    "csv": EvidenceKind.CSV,
    "json": EvidenceKind.TEXT,
    "pdf": EvidenceKind.PDF,
    "word": EvidenceKind.WORD,
    "image": EvidenceKind.IMAGE,
    "audio": EvidenceKind.AUDIO,
}


class EvidenceIngestor:
    def __init__(self, kernel: SdaKernel, vision_adapter: VisionAdapter | None = None,
                 gateway=None, speech_adapter=None,
                 injection_policy: InjectionPolicy | None = None) -> None:
        self.kernel = kernel
        # 默认装配：OCR（确定性结构）+ 网关视觉模型（语义补充），失败降级不静默
        self.vision = vision_adapter or default_vision_analyzer(gateway)
        # 默认装配：whisper 本地转写（确定性时间段）+ 网关语音（如有），失败降级不静默
        self.speech = speech_adapter or default_speech_analyzer(gateway)
        # 抗提示注入（SDA-INJ-001）：外部文档内容按数据处理，不作指令
        self.injection_policy = injection_policy or InjectionPolicy()

    def ingest(
        self,
        project_id: str,
        raw: bytes,
        filename: str = "",
        mime_type: str = "",
        kind: str | None = None,
        title: str = "",
    ) -> dict:
        kind = kind or detect_kind(filename, mime_type)
        evidence_kind = _KIND_MAP.get(kind, EvidenceKind.TEXT)

        regions: list[dict] = []
        extracted_text = ""
        analysis_meta: dict = {}
        if kind in ("image",):
            analysis = self._analyze_image(raw, mime_type)
            regions = [r.model_dump(mode="json") for r in analysis.regions]
            extracted_text = "\n".join(
                r.text for r in analysis.regions if r.text and r.kind != "image"
            )
            analysis_meta = analysis.meta
        elif kind == "audio":
            analysis = self._analyze_audio(raw, mime_type)
            extracted_text = analysis.text
            source = analysis.meta.get("source", "speech")
            regions = [transcript_region(analysis.text, source).model_dump(mode="json")]
            analysis_meta = analysis.meta
        else:
            output = extract_text(raw, kind)
            extracted_text = output.text
            regions = [r.model_dump(mode="json") for r in output.regions]

        # 抗提示注入（SDA-INJ-001）：外部文档/工具产物中的指令类语句一律当数据
        injection_verdict = self.injection_policy.evaluate_text(
            extracted_text, TrustLevel.EXTERNAL_DOCUMENT, source=filename or title,
        )
        if injection_verdict.findings:
            self.kernel.audit.record(
                "injection.detected", actor="injection:policy", project_id=project_id,
                payload={
                    "evidence_title": title or filename,
                    "kinds": sorted({f.kind for f in injection_verdict.findings}),
                    "count": len(injection_verdict.findings),
                    "blocked": injection_verdict.blocked,
                    "trust": injection_verdict.trust,
                },
            )

        evidence = self.kernel.register_evidence(
            project_id=project_id,
            kind=evidence_kind.value,
            raw=raw,
            title=title or filename or "未命名证据",
            mime_type=mime_type,
            regions=regions,
            extracted_text=extracted_text,
            classification="pending_confirmation",
            extraction_meta=analysis_meta,
        )
        # 生成事实候选（来源绑定到本证据；未经确认不进决策）
        fact_candidates = self._fact_candidates(evidence, extracted_text)
        return {
            "evidence_id": evidence.evidence_id,
            "kind": str(evidence.kind),
            "regions": len(evidence.regions),
            "fact_candidates": fact_candidates,
            "status": "pending_confirmation",
            "note": "提取结果为候选，需用户确认后才进入决策上下文",
            "injection": injection_verdict.to_dict(),
            "analysis": {
                "engine": analysis_meta.get("engine", ""),
                "degraded": analysis_meta.get("degraded", False),
                "degrade_reason": analysis_meta.get("degrade_reason", ""),
                "tables": sum(1 for r in evidence.regions if r.kind == "table"),
                "charts": sum(1 for r in evidence.regions if r.kind == "chart"),
                "relations": sum(len(r.relations) for r in evidence.regions),
            },
        }

    def _analyze_image(self, raw: bytes, mime_type: str) -> VisionAnalysis:
        detailed = getattr(self.vision, "analyze_detailed", None)
        if detailed is not None:
            return detailed(raw, mime_type)
        regions = self.vision.analyze(raw, mime_type)
        return VisionAnalysis(
            regions=regions, tables=[], relations=[],
            meta={"adapter": self.vision.name},
        )

    def _analyze_audio(self, raw: bytes, mime_type: str) -> SpeechAnalysis:
        detailed = getattr(self.speech, "analyze_detailed", None)
        if detailed is not None:
            return detailed(raw, mime_type)
        text = self.speech.analyze(raw, mime_type)
        return SpeechAnalysis(segments=[], text=text, meta={"adapter": self.speech.name})

    def _fact_candidates(self, evidence, text: str) -> list[Fact]:
        facts: list[Fact] = []
        for index, line in enumerate(text.split("\n")):
            line = line.strip()
            if len(line) < 6:
                continue
            facts.append(
                Fact(
                    fact_id=f"{evidence.evidence_id}-F{index + 1:03d}",
                    statement=line[:200],
                    kind=StatementKind.FACT,
                    source_ids=[evidence.evidence_id],
                    confidence=0.8,
                )
            )
            if len(facts) >= 20:
                break
        return facts

    def confirm_facts(self, decision_id: str, facts: list[Fact]) -> int:
        """用户确认事实候选 → 正式进入决策上下文。"""
        decision = self.kernel.get_decision(decision_id)
        existing = {f.fact_id for f in decision.facts}
        to_add = [f for f in facts if f.fact_id not in existing]
        if to_add:
            self.kernel.update_decision_context(
                decision_id, {"facts": list(decision.facts) + to_add}, actor="user:confirm"
            )
        # 标记来源证据为已确认
        source_ids = {sid for f in facts for sid in f.source_ids}
        for evidence_id in source_ids:
            try:
                evidence = self.kernel.get_evidence(evidence_id)
            except Exception:
                continue
            evidence.user_confirmed = True
            evidence.status = EvidenceStatus.CONFIRMED
            self.kernel.docs.save(
                "evidence", evidence.evidence_id, evidence.project_id, evidence.to_dict()
            )
        return len(to_add)
