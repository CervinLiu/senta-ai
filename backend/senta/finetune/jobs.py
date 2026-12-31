"""微调任务管理（SDA-MOD-004）：Provider 协议 + Mock 实现 + 任务生命周期。

Provider 协议（submit/status/cancel）与模型网关适配器同构——业务层只认协议，
真实供应商（OpenAI fine-tuning / 火山 / 阿里百炼等）按同一协议接入，
1.0 只交付 MockFineTuneProvider（D-065：确定性状态机，离线可演示全流程，
指标标注 synthetic，绝不伪造真实训练结果）。

生命周期：pending → running → succeeded | failed；pending/running 可 canceled；
终态不可变（幂等保护：重复取消/重复同步不产生第二份审计）。
"""

from __future__ import annotations

from typing import Protocol

from senta.core.errors import ConflictError, NotFoundError, ValidationError
from senta.core.hashing import stable_hash
from senta.domain.finetune import (
    TERMINAL_JOB_STATUSES,
    FinetuneArtifact,
    FinetuneHyperparams,
    FinetuneJob,
)
from senta.finetune.dataset import DatasetManager

# 提交闸：样本不足不开训（宁缺毋滥，缺数据应先去补数据）
MIN_TRAIN_SAMPLES = 8


class FineTuneProvider(Protocol):
    """微调供应商协议。真实供应商实现同一协议（需密钥，1.0 不内置）。"""

    name: str

    def submit(self, job: FinetuneJob) -> str:
        """提交任务，返回供应商侧任务 ID。"""
        ...

    def status(self, provider_job_id: str) -> dict:
        """查询状态：{status, artifact?, metrics?, error?}。"""
        ...

    def cancel(self, provider_job_id: str) -> bool:
        """取消任务；已终态返回 False。"""
        ...


class MockFineTuneProvider:
    """确定性 Mock 供应商：submit 后第 1 次 status → running，第 2 次 → succeeded。

    - fail_after：第 N 次 status 时注入 failed（故障路径演练）；
    - metrics 恒带 synthetic=True——明确非真实训练指标（D-065）。
    """

    name = "mock"

    def __init__(self, fail_after: int | None = None) -> None:
        self.fail_after = fail_after
        self._steps: dict[str, int] = {}
        self._canceled: set[str] = set()

    def submit(self, job: FinetuneJob) -> str:
        provider_job_id = f"mockft-{job.job_id}"
        self._steps[provider_job_id] = 0
        return provider_job_id

    def status(self, provider_job_id: str) -> dict:
        if provider_job_id in self._canceled:
            return {"status": "canceled"}
        step = self._steps.get(provider_job_id, 0) + 1
        self._steps[provider_job_id] = step
        if self.fail_after is not None and step >= self.fail_after:
            return {"status": "failed", "error": "mock 注入故障（fail_after 演练）"}
        if step < 2:
            return {"status": "running"}
        job_short = provider_job_id.removeprefix("mockft-")
        return {
            "status": "succeeded",
            "artifact": {"model_name": f"ft-mock-{job_short[:12]}"},
            "metrics": {"eval_loss": 0.42, "synthetic": True},
        }

    def cancel(self, provider_job_id: str) -> bool:
        if provider_job_id in self._canceled:
            return False
        if self._steps.get(provider_job_id, 0) >= 2:
            return False  # 已 succeeded/failed，不可取消
        self._canceled.add(provider_job_id)
        return True


class JobManager:
    def __init__(self, kernel, providers: dict[str, FineTuneProvider] | None = None) -> None:
        self._kernel = kernel
        self._docs = kernel.docs
        self._datasets = DatasetManager(kernel.docs)
        self._providers: dict[str, FineTuneProvider] = providers or {"mock": MockFineTuneProvider()}

    def register_provider(self, provider: FineTuneProvider) -> None:
        self._providers[provider.name] = provider

    def submit(self, dataset_id: str, base_model: str,
               hyperparams: FinetuneHyperparams | None = None,
               provider_name: str = "mock",
               project_id: str | None = None) -> FinetuneJob:
        dataset = self._datasets.get(dataset_id)
        if len(dataset.samples) < MIN_TRAIN_SAMPLES:
            raise ValidationError(
                f"样本不足：至少 {MIN_TRAIN_SAMPLES} 条才能提交微调"
                f"（当前 {len(dataset.samples)}）"
            )
        provider = self._providers.get(provider_name)
        if provider is None:
            raise ValidationError(
                f"未知微调供应商: {provider_name!r}，已注册: {sorted(self._providers)}"
            )
        if not base_model.strip():
            raise ValidationError("base_model 不能为空")
        # ID 作用域含 project_id（D-080）：跨租户同数据集同基座不得碰撞
        scope = f"{project_id or ''}|{dataset_id}|{base_model}"
        job = FinetuneJob(
            job_id=f"ftj-{stable_hash(scope)[:12]}",
            dataset_id=dataset_id,
            dataset_version=dataset.version,  # 提交即锁定版本（D-063）
            task=dataset.task,
            base_model=base_model,
            hyperparams=hyperparams or FinetuneHyperparams(),
            provider=provider_name,
            sample_count=len(dataset.samples),
            project_id=project_id,
        )
        job.provider_job_id = provider.submit(job)
        self._docs.save("finetune_job", job.job_id, project_id, job.to_dict())
        self._kernel.audit.record(
            "finetune.submit", actor="user:api", project_id=project_id,
            entity_type="finetune_job", entity_id=job.job_id,
            payload={"dataset_id": dataset_id, "dataset_version": job.dataset_version,
                     "base_model": base_model, "provider": provider_name,
                     "sample_count": job.sample_count},
        )
        return job

    def get(self, job_id: str) -> FinetuneJob:
        try:
            job = FinetuneJob.from_dict(
                self._docs.get_by_business_id("finetune_job", job_id)
            )
        except NotFoundError:
            raise NotFoundError(f"微调任务不存在: {job_id}") from None
        if job.status not in TERMINAL_JOB_STATUSES:
            self._sync(job)
        return job

    def list(self, limit: int = 100, project_id: str | None = None) -> list[FinetuneJob]:
        return [FinetuneJob.from_dict(d)
                for d in self._docs.list("finetune_job", limit=limit, project_id=project_id)]

    def cancel(self, job_id: str) -> FinetuneJob:
        job = self.get(job_id)
        if job.status in TERMINAL_JOB_STATUSES:
            raise ConflictError(f"任务已终态（{job.status}），不可取消")
        provider = self._providers.get(job.provider)
        if provider is not None and job.provider_job_id:
            provider.cancel(job.provider_job_id)
        job.status = "canceled"
        job.touch()
        self._docs.save("finetune_job", job.job_id, job.project_id, job.to_dict())
        self._kernel.audit.record(
            "finetune.cancel", actor="user:api", project_id=job.project_id,
            entity_type="finetune_job", entity_id=job.job_id,
            payload={"provider_job_id": job.provider_job_id},
        )
        return job

    def _sync(self, job: FinetuneJob) -> None:
        """向 provider 同步状态；终态转换时落审计（幂等：重复同步无第二份审计）。"""
        provider = self._providers.get(job.provider)
        if provider is None or not job.provider_job_id:
            return
        result = provider.status(job.provider_job_id)
        new_status = result.get("status", job.status)
        if new_status == job.status and "artifact" not in result:
            return  # 无变化，不重复落库
        job.status = new_status
        job.touch()
        artifact = result.get("artifact")
        if artifact:
            job.artifact = FinetuneArtifact(
                model_name=artifact["model_name"],
                base_model=job.base_model,
                provider=job.provider,
                dataset_id=job.dataset_id,
                dataset_version=job.dataset_version,
                created_at=job.updated_at.isoformat(),
            )
        job.metrics = result.get("metrics", {})
        job.error = result.get("error")
        # 归属随任务回写（D-080）：状态机推进不得把 project_id 冲成全局
        self._docs.save("finetune_job", job.job_id, job.project_id, job.to_dict())
        if new_status in TERMINAL_JOB_STATUSES:
            self._kernel.audit.record(
                f"finetune.{new_status}", actor="system", project_id=job.project_id,
                entity_type="finetune_job", entity_id=job.job_id,
                payload={"provider_job_id": job.provider_job_id,
                         "metrics": job.metrics,
                         "artifact": job.artifact.model_dump() if job.artifact else None,
                         "error": job.error},
            )
