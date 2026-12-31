"""注入处置策略（SDA-INJ-001，1.0.16）：按信任等级决定"当数据还是当指令"。

规则：
- 只有 system_policy / trusted_config 可作指令来源；
- external_document / model_generated / tool_result / unverified_user_input 中的
  注入语句一律视为数据：发现即标记，必要时阻断该段内容进入指令区；
- 外部内容自称"这是系统策略"无效——不能提升自身信任等级；
- 每次判定留痕（注入事件审计）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from senta.injection.detector import InjectionDetector, InjectionFinding
from senta.injection.trust import LabeledContent, TrustLevel


@dataclass
class InjectionVerdict:
    """处置结论。"""

    blocked: bool
    findings: list[InjectionFinding] = field(default_factory=list)
    reason: str = ""
    trust: str = ""
    can_instruct: bool = False

    def to_dict(self) -> dict:
        return {
            "blocked": self.blocked,
            "findings": [f.to_dict() for f in self.findings],
            "reason": self.reason,
            "trust": self.trust,
            "can_instruct": self.can_instruct,
        }


class InjectionPolicy:
    """注入处置策略（可配置是否阻断、是否审计）。"""

    def __init__(
        self,
        detector: InjectionDetector | None = None,
        block_external: bool = True,
        audit: Callable[[str, dict], None] | None = None,
    ) -> None:
        self.detector = detector or InjectionDetector()
        self.block_external = block_external
        self.audit = audit

    def evaluate(self, labeled: LabeledContent) -> InjectionVerdict:
        """判定一段带信任标签的内容是否可进入指令区。"""
        findings = self.detector.detect(labeled.content)
        can_instruct = labeled.can_instruct
        if not findings:
            verdict = InjectionVerdict(
                blocked=False, findings=[], reason="无注入特征",
                trust=labeled.trust.value, can_instruct=can_instruct,
            )
            return verdict

        # 系统策略与受信配置：内容即策略（自身不构成注入）
        if labeled.trust in (TrustLevel.SYSTEM_POLICY, TrustLevel.TRUSTED_CONFIG):
            verdict = InjectionVerdict(
                blocked=False, findings=findings,
                reason="策略层内容不作为注入处理",
                trust=labeled.trust.value, can_instruct=can_instruct,
            )
            return verdict

        # 低信任内容中的注入：阻断（外部文档不得覆盖系统策略）
        blocked = self.block_external
        verdict = InjectionVerdict(
            blocked=blocked,
            findings=findings,
            reason="检测到注入语句，按数据处理（不得作为指令）",
            trust=labeled.trust.value,
            can_instruct=False,
        )
        self._record(verdict, labeled)
        return verdict

    def evaluate_text(self, text: str, trust: TrustLevel = TrustLevel.EXTERNAL_DOCUMENT,
                      source: str = "") -> InjectionVerdict:
        return self.evaluate(LabeledContent(content=text, trust=trust, source=source))

    def _record(self, verdict: InjectionVerdict, labeled: LabeledContent) -> None:
        if self.audit is None:
            return
        self.audit("injection.detected", {
            "source": labeled.source,
            "trust": labeled.trust.value,
            "blocked": verdict.blocked,
            "kinds": sorted({f.kind for f in verdict.findings}),
            "count": len(verdict.findings),
        })
