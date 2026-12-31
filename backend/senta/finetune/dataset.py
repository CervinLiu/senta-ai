"""微调数据集管理（SDA-MOD-004）：CRUD、批量校验、确定性切分、导出。

- 数据集落 docs 存储（kind=finetune_dataset），与全部实体同一治理链；
- 切分确定性：按样本内容哈希排序后按比例切（同内容同切分，实验可复现）；
- 版本 = 内容哈希（FinetuneDataset.version），任务提交即锁定（D-063）。
"""

from __future__ import annotations

from senta.core.errors import NotFoundError, ValidationError
from senta.core.hashing import stable_hash
from senta.domain.finetune import FINETUNE_TASKS, FinetuneDataset, FinetuneSample
from senta.finetune.formats import parse_jsonl, to_jsonl, validate_samples

MIN_SAMPLES_FOR_SPLIT = 2


class DatasetManager:
    def __init__(self, docs) -> None:
        self._docs = docs

    def create(self, name: str, task: str, description: str = "",
               train_ratio: float = 0.8, split_seed: str = "sda-default",
               project_id: str | None = None) -> FinetuneDataset:
        if task not in FINETUNE_TASKS:
            raise ValidationError(f"task 非法: {task!r}，可选 {list(FINETUNE_TASKS)}")
        if not 0.5 <= train_ratio < 1.0:
            raise ValidationError("train_ratio 须在 [0.5, 1.0)（验证集至少 1 条）")
        # ID 作用域含 project_id（D-080）：跨租户同名数据集不得碰撞——
        # 业务 ID 相同会让 get_by_business_id 只返回最后保存者，等于互相覆盖。
        scope = f"{project_id or ''}|{name}|{task}"
        dataset = FinetuneDataset(
            dataset_id=f"ds-{stable_hash(scope)[:12]}",
            name=name, task=task, description=description,
            train_ratio=train_ratio, split_seed=split_seed,
            project_id=project_id,
        )
        self._docs.save("finetune_dataset", dataset.dataset_id, project_id, dataset.to_dict())
        return dataset

    def get(self, dataset_id: str) -> FinetuneDataset:
        try:
            return FinetuneDataset.from_dict(
                self._docs.get_by_business_id("finetune_dataset", dataset_id)
            )
        except NotFoundError:
            raise NotFoundError(f"数据集不存在: {dataset_id}") from None

    def list(self, limit: int = 100, project_id: str | None = None) -> list[FinetuneDataset]:
        return [FinetuneDataset.from_dict(d)
                for d in self._docs.list("finetune_dataset", limit=limit, project_id=project_id)]

    def add_samples(self, dataset_id: str, samples: list[FinetuneSample]) -> FinetuneDataset:
        """批量添加：任一非法整体拒绝（D-062），不留半成品。"""
        dataset = self.get(dataset_id)
        for s in samples:
            if s.task != dataset.task:
                raise ValidationError(
                    f"样本 task={s.task!r} 与数据集 task={dataset.task!r} 不一致"
                )
        validate_samples(samples)
        for i, s in enumerate(samples):
            if not s.sample_id:
                s.sample_id = f"{dataset_id}-{len(dataset.samples) + i}"
        dataset.samples.extend(samples)
        dataset.touch()
        # 归属回写用 dataset.project_id（D-080）：状态变更不得把项目归属冲掉
        self._docs.save("finetune_dataset", dataset.dataset_id,
                        dataset.project_id, dataset.to_dict())
        return dataset

    def import_jsonl(self, dataset_id: str, text: str) -> FinetuneDataset:
        dataset = self.get(dataset_id)
        samples = parse_jsonl(text, dataset.task)
        return self.add_samples(dataset_id, samples)

    def split(self, dataset_id: str) -> dict[str, list[FinetuneSample]]:
        """确定性切分：split_seed + 内容哈希排序 → 前 train_ratio 为训练集，其余验证集。

        seed 参与排序键：不同 seed 得不同切分（多组对照实验），
        同 seed + 同内容必得同一切分（实验可复现）。
        """
        dataset = self.get(dataset_id)
        if len(dataset.samples) < MIN_SAMPLES_FOR_SPLIT:
            raise ValidationError(
                f"样本不足：至少 {MIN_SAMPLES_FOR_SPLIT} 条才能切分（当前 {len(dataset.samples)}）"
            )

        def _sort_key(s: FinetuneSample) -> tuple[str, str]:
            return (stable_hash([dataset.split_seed, s.content_hash()]), s.sample_id)

        ordered = sorted(dataset.samples, key=_sort_key)
        cut = max(1, int(len(ordered) * dataset.train_ratio))
        cut = min(cut, len(ordered) - 1)  # 验证集至少 1 条
        return {"train": ordered[:cut], "valid": ordered[cut:]}

    def export_jsonl(self, dataset_id: str, split: str = "train") -> str:
        if split not in ("train", "valid", "all"):
            raise ValidationError(f"split 非法: {split!r}，可选 train/valid/all")
        dataset = self.get(dataset_id)
        if split == "all":
            return to_jsonl(dataset.samples)
        return to_jsonl(self.split(dataset_id)[split])

    def stats(self, dataset_id: str) -> dict:
        dataset = self.get(dataset_id)
        return {"dataset_id": dataset.dataset_id, "version": dataset.version,
                "task": dataset.task, **dataset.stats()}
