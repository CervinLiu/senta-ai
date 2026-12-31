"""微调 API（SDA-MOD-004）：数据集 CRUD/导入导出 + 任务提交/查询/取消。

治理语义：
- 批量样本任一非法整体拒绝（400 带定位），不留半成品（D-062）；
- 任务提交即锁定数据集版本（响应带 dataset_version）；
- 产物只注册不自动生效（artifact 仅记录，接入生产需显式配置，D-064）；
- 租户隔离（D-080）：数据集/任务按 project_id 归属，project_id=None 为部署级共享；
  跨租户 403 不泄露存在性，列表只见"本租户 + 共享"。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import (
    ensure_project_tenant,
    get_kernel,
    get_tenant,
    ok,
    require_api_key,
)
from senta.core.errors import NotFoundError
from senta.domain.finetune import FinetuneHyperparams, FinetuneSample
from senta.finetune import DatasetManager, JobManager

router = APIRouter(prefix="/finetune", dependencies=[Depends(require_api_key)])


def get_dataset_manager(request: Request) -> DatasetManager:
    manager = getattr(request.app.state, "dataset_manager", None)
    if manager is None:
        manager = DatasetManager(get_kernel(request).docs)
        request.app.state.dataset_manager = manager
    return manager


def get_job_manager(request: Request) -> JobManager:
    manager = getattr(request.app.state, "job_manager", None)
    if manager is None:
        manager = JobManager(get_kernel(request))
        request.app.state.job_manager = manager
    return manager


def _ensure_project(request: Request, project_id: str | None) -> None:
    """传了 project_id 就先过租户闸（D-080）；None = 部署级共享，不设闸。"""
    if project_id:
        ensure_project_tenant(request, get_kernel(request).get_project(project_id))


def _visible_to_tenant(request: Request, project_id: str | None) -> bool:
    """列表可见性（D-080）：本租户项目 + 部署级共享（None）；他租户与已删项目不可见。"""
    if project_id is None:
        return True
    try:
        project = get_kernel(request).get_project(project_id)
    except NotFoundError:
        return False
    return project.tenant_id == get_tenant(request)


def _ensure_dataset_tenant(request: Request, manager: DatasetManager, dataset_id: str) -> None:
    """数据集归属链（D-080）：dataset.project_id → project → 租户校验。"""
    dataset = manager.get(dataset_id)
    _ensure_project(request, dataset.project_id)


def _ensure_job_tenant(request: Request, job_id: str) -> None:
    """任务归属链（D-080）：job.project_id → project → 租户校验。

    直查文档而非 manager.get：get 会向 provider 同步状态机，
    跨租户请求必须在任何副作用发生前被拒（授权先于副作用）。
    """
    from senta.domain.finetune import FinetuneJob

    doc = get_kernel(request).docs.get_by_business_id("finetune_job", job_id)
    job = FinetuneJob.from_dict(doc)
    _ensure_project(request, job.project_id)


# ================= 数据集 =================


@router.post("/datasets")
def create_dataset(request: Request, body: dict):
    manager = get_dataset_manager(request)
    project_id = body.get("project_id") or None
    _ensure_project(request, project_id)
    dataset = manager.create(
        name=body.get("name", ""),
        task=body.get("task", ""),
        description=body.get("description", ""),
        train_ratio=float(body.get("train_ratio", 0.8)),
        project_id=project_id,
    )
    return ok(dataset.to_dict(), request)


@router.get("/datasets")
def list_datasets(request: Request, project_id: str = ""):
    manager = get_dataset_manager(request)
    _ensure_project(request, project_id or None)
    rows = manager.list(project_id=project_id or None)
    visible = [d for d in rows if _visible_to_tenant(request, d.project_id)]
    return ok([d.to_dict() for d in visible], request)


@router.get("/datasets/{dataset_id}")
def get_dataset(request: Request, dataset_id: str):
    manager = get_dataset_manager(request)
    _ensure_dataset_tenant(request, manager, dataset_id)
    dataset = manager.get(dataset_id)
    return ok({**dataset.to_dict(), "stats": manager.stats(dataset_id)},
              request)


@router.post("/datasets/{dataset_id}/samples")
def add_samples(request: Request, dataset_id: str, body: dict):
    manager = get_dataset_manager(request)
    _ensure_dataset_tenant(request, manager, dataset_id)
    raw = body.get("samples", [])
    if not isinstance(raw, list) or not raw:
        from senta.core.errors import ValidationError

        raise ValidationError("samples 必须为非空数组")
    samples = [FinetuneSample.model_validate(item) for item in raw]
    dataset = manager.add_samples(dataset_id, samples)
    return ok({"dataset_id": dataset.dataset_id, "count": len(dataset.samples),
               "version": dataset.version}, request)


@router.post("/datasets/{dataset_id}/import")
def import_jsonl(request: Request, dataset_id: str, body: dict):
    manager = get_dataset_manager(request)
    _ensure_dataset_tenant(request, manager, dataset_id)
    dataset = manager.import_jsonl(dataset_id, body.get("jsonl", ""))
    return ok({"dataset_id": dataset.dataset_id, "count": len(dataset.samples),
               "version": dataset.version}, request)


@router.get("/datasets/{dataset_id}/export")
def export_jsonl(request: Request, dataset_id: str, split: str = "train"):
    manager = get_dataset_manager(request)
    _ensure_dataset_tenant(request, manager, dataset_id)
    text = manager.export_jsonl(dataset_id, split)
    return ok({"dataset_id": dataset_id, "split": split, "jsonl": text},
              request)


# ================= 任务 =================


@router.post("/jobs")
def submit_job(request: Request, body: dict):
    manager = get_job_manager(request)
    project_id = body.get("project_id") or None
    _ensure_project(request, project_id)
    job = manager.submit(
        dataset_id=body.get("dataset_id", ""),
        base_model=body.get("base_model", ""),
        hyperparams=FinetuneHyperparams.model_validate(body.get("hyperparams", {})),
        provider_name=body.get("provider", "mock"),
        project_id=project_id,
    )
    return ok(job.to_dict(), request)


@router.get("/jobs")
def list_jobs(request: Request, project_id: str = ""):
    manager = get_job_manager(request)
    _ensure_project(request, project_id or None)
    rows = manager.list(project_id=project_id or None)
    visible = [j for j in rows if _visible_to_tenant(request, j.project_id)]
    return ok([j.to_dict() for j in visible], request)


@router.get("/jobs/{job_id}")
def get_job(request: Request, job_id: str):
    manager = get_job_manager(request)
    _ensure_job_tenant(request, job_id)
    return ok(manager.get(job_id).to_dict(), request)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(request: Request, job_id: str):
    manager = get_job_manager(request)
    _ensure_job_tenant(request, job_id)
    return ok(manager.cancel(job_id).to_dict(), request)
