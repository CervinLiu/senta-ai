"""证据 API：上传/提取/修正/删除。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile

from senta.api.deps import ensure_project_tenant, get_kernel, ok, require_api_key
from senta.context.withdrawal import WithdrawalFailure, get_withdrawal, withdraw_evidence
from senta.core.errors import ValidationError
from senta.evidence import EvidenceIngestor, default_speech_analyzer, default_vision_analyzer
from senta.evidence.speech import RawOnlySpeechAdapter

router = APIRouter(dependencies=[Depends(require_api_key)])
MAX_EVIDENCE_BYTES = 20 * 1024 * 1024
_READ_CHUNK_BYTES = 1024 * 1024


def _ensure_evidence_tenant(request: Request, kernel, evidence_id: str,
                            allow_withdrawn: bool = False) -> None:
    """证据归属链（D-080）：evidence.project_id → project → 租户校验。"""
    tombstone = get_withdrawal(kernel, evidence_id)
    if tombstone is not None:
        ensure_project_tenant(request, kernel.get_project(tombstone["project_id"]))
        if not allow_withdrawn:
            raise HTTPException(status_code=410, detail={"error": {
                "code": "evidence_withdrawn", "message": "资料已撤回，不可再提取或修改",
                "retryable": False, "details": {"evidence_id": evidence_id},
            }})
        return
    evidence = kernel.get_evidence(evidence_id)
    ensure_project_tenant(request, kernel.get_project(evidence.project_id))


def _ingestor(request: Request):
    kernel = get_kernel(request)
    gateway = getattr(request.app.state, "gateway", None)
    config = getattr(request.app.state, "config", kernel.config)
    voice = config.get("isolation", {}).get("voice", {})
    speech_disabled = (
        config.get("profile") == "production"
        and voice.get("local_enabled") is False
        and voice.get("cloud_enabled") is False
    )
    # 默认视觉装配：OCR 结构化 + 网关视觉模型（如有）；引擎失败降级写入 meta
    # production 禁用时不装配 Whisper/网关；原 test 默认本地行为保持兼容。
    speech = RawOnlySpeechAdapter() if speech_disabled else default_speech_analyzer(gateway)
    return EvidenceIngestor(
        kernel,
        vision_adapter=default_vision_analyzer(gateway),
        gateway=gateway,
        speech_adapter=speech,
    )


async def _read_upload_limited(request: Request, file: UploadFile) -> bytes:
    """以固定块读取上传，并在读取前后执行 20 MiB 原始文件限制。

    Content-Length 是 multipart 总长度，只用于明显超限的早拒；最终以文件原始
    字节数裁决，避免 multipart 边界开销误拒恰好 20 MiB 的合规文件。
    """
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_EVIDENCE_BYTES + _READ_CHUNK_BYTES:
                raise ValidationError(
                    "证据文件超过 20 MiB 上限",
                    details={"max_bytes": MAX_EVIDENCE_BYTES},
                )
        except ValueError:
            # 无法解析的传输头不能绕过下方逐块文件实测限制。
            pass

    chunks: list[bytes] = []
    received = 0
    while True:
        chunk = await file.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        received += len(chunk)
        if received > MAX_EVIDENCE_BYTES:
            raise ValidationError(
                "证据文件超过 20 MiB 上限",
                details={"max_bytes": MAX_EVIDENCE_BYTES},
            )
        chunks.append(chunk)
    return b"".join(chunks)


@router.post("/projects/{project_id}/evidence")
async def upload_evidence(request: Request, project_id: str, file: UploadFile = File(...),
                          title: str = Form(default="")):
    # 先鉴权/归属校验，后读取任何上传字节，避免越权请求消耗解析/提取资源。
    kernel = get_kernel(request)
    ensure_project_tenant(request, kernel.get_project(project_id))
    raw = await _read_upload_limited(request, file)
    ingestor = _ingestor(request)
    result = ingestor.ingest(
        project_id=project_id, raw=raw, filename=file.filename or "",
        mime_type=file.content_type or "", title=title,
    )
    return ok(result, request)


@router.post("/evidence/{evidence_id}/extract")
def extract_evidence(request: Request, evidence_id: str):
    kernel = get_kernel(request)
    ingestor = _ingestor(request)
    _ensure_evidence_tenant(request, kernel, evidence_id)
    evidence = kernel.get_evidence(evidence_id)
    raw = kernel.storage.objects().get(evidence.raw_ref)
    result = ingestor.ingest(
        project_id=evidence.project_id, raw=raw,
        kind=str(evidence.kind), title=evidence.title, mime_type=evidence.mime_type,
    )
    return ok(result, request)


@router.get("/evidence/{evidence_id}")
def get_evidence(request: Request, evidence_id: str):
    kernel = get_kernel(request)
    _ensure_evidence_tenant(request, kernel, evidence_id)
    return ok(kernel.get_evidence(evidence_id).to_dict(), request)


@router.patch("/evidence/{evidence_id}")
def patch_evidence(request: Request, evidence_id: str, body: dict):
    kernel = get_kernel(request)
    _ensure_evidence_tenant(request, kernel, evidence_id)
    allowed = {"classification", "title", "extracted_text", "support_score",
               "user_confirmed", "status"}
    changes = {k: v for k, v in body.items() if k in allowed}
    return ok(kernel.patch_evidence(evidence_id, changes).to_dict(), request)


@router.delete("/evidence/{evidence_id}")
def delete_evidence(request: Request, evidence_id: str):
    kernel = get_kernel(request)
    _ensure_evidence_tenant(request, kernel, evidence_id, allow_withdrawn=True)
    try:
        result = withdraw_evidence(kernel, evidence_id)
    except WithdrawalFailure as exc:
        raise HTTPException(status_code=503, detail={"error": {
            "code": "evidence_withdrawal_incomplete", "message": str(exc),
            "retryable": True, "details": {"evidence_id": evidence_id,
                                          "withdrawn": True, "stage": exc.stage},
        }}) from exc
    return ok(result, request)
