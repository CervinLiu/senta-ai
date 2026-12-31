"""内容凭证适配器（SDA-PRV-001，1.0.16）：C2PA Content Credentials 协议预留。

现状（SDA 1.0.16 交付口径）：
- 协议与接口已就绪（ContentCredentialProvider 抽象 + C2PA 适配器骨架）；
- 默认部署使用 NullContentCredentialProvider：明确返回 unsupported，
  不伪造"已签发 C2PA 凭证"——属"仅协议预留"一档（最终报告如实标注）；
- 接入真实 C2PA 工具时只需实现同一接口，不改上游调用方。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

from senta.provenance.attestation import OutputAttestation


@dataclass
class CredentialStatus:
    """凭证状态。"""

    state: str            # unsupported / unavailable / active / failed
    detail: str = ""
    provider: str = ""

    def to_dict(self) -> dict:
        return {"state": self.state, "detail": self.detail, "provider": self.provider}


@dataclass
class CredentialResult:
    """签发结果。"""

    issued: bool
    status: CredentialStatus
    credential_id: str = ""
    claims: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "issued": self.issued,
            "status": self.status.to_dict(),
            "credential_id": self.credential_id,
            "claims": dict(self.claims),
        }


@runtime_checkable
class ContentCredentialProvider(Protocol):
    """内容凭证提供方协议。"""

    def status(self) -> CredentialStatus: ...

    def issue(self, attestation: OutputAttestation, content: str) -> CredentialResult: ...


class NullContentCredentialProvider:
    """默认实现：不签发，明确 unsupported（不伪造能力）。"""

    provider_name = "null"

    def status(self) -> CredentialStatus:
        return CredentialStatus(
            state="unsupported",
            detail="当前部署未接入 C2PA 工具链，仅保留协议与接口",
            provider=self.provider_name,
        )

    def issue(self, attestation: OutputAttestation, content: str) -> CredentialResult:
        return CredentialResult(
            issued=False,
            status=self.status(),
            claims={"content_hash": attestation.content_hash},
        )


class C2PAAdapter:
    """C2PA 适配器骨架：外部工具未接入时返回 unavailable（协议预留）。

    接入方式（未来）：提供 sign_content_manifest(content, manifest) 的可调用对象，
    本类负责组装 claims、解析返回的 credential id。
    """

    provider_name = "c2pa"

    def __init__(self, signer=None) -> None:
        self._signer = signer

    def status(self) -> CredentialStatus:
        if self._signer is None:
            return CredentialStatus(
                state="unavailable",
                detail="未配置外部 C2PA 签名器（协议预留）",
                provider=self.provider_name,
            )
        return CredentialStatus(state="active", detail="外部 C2PA 签名器已配置",
                                provider=self.provider_name)

    def issue(self, attestation: OutputAttestation, content: str) -> CredentialResult:
        if self._signer is None:
            return CredentialResult(issued=False, status=self.status(),
                                    claims={"content_hash": attestation.content_hash})
        try:
            credential_id = self._signer(content, attestation.to_dict())
        except Exception as exc:  # 外部工具失败不得影响主流程
            return CredentialResult(
                issued=False,
                status=CredentialStatus(state="failed", detail=str(exc),
                                        provider=self.provider_name),
                claims={"content_hash": attestation.content_hash},
            )
        return CredentialResult(
            issued=True,
            status=self.status(),
            credential_id=str(credential_id),
            claims={"content_hash": attestation.content_hash},
        )
