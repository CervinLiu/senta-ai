"""微调领域模型（SDA-MOD-004）：样本、数据集、任务与产物。

设计约束：
- 微调只针对局部任务，不训练全能基础模型（D-009）；
- 数据集版本 = 内容哈希，任务提交即锁定版本（D-063，实验可复现）；
- 产物只注册不自动生效，接入生产需显式配置（D-064）。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from senta.domain.base import SdaEntity

# 任务类型：对话微调 / 偏好对（DPO 类）/ 单标签分类
FINETUNE_TASKS = ("dialogue", "preference", "classification")
# 对话角色（与 OpenAI 消息格式一致）
CHAT_ROLES = ("system", "user", "assistant")
# 任务状态机：pending → running → succeeded | failed；pending/running 可 canceled
JOB_STATUSES = ("pending", "running", "succeeded", "failed", "canceled")
TERMINAL_JOB_STATUSES = ("succeeded", "failed", "canceled")


class Message(BaseModel):
    """对话消息（dialogue / preference 任务共用）。"""

    role: str
    content: str


class FinetuneSample(BaseModel):
    """一条微调样本。按 task 使用不同字段（见 formats.validate_sample）。"""

    sample_id: str = ""
    task: str
    # dialogue：完整多轮对话（末条须为 assistant）
    messages: list[Message] = Field(default_factory=list)
    # preference：同一提示的优选/劣选回答
    chosen: list[Message] = Field(default_factory=list)
    rejected: list[Message] = Field(default_factory=list)
    # classification：输入文本 + 单标签
    input: str = ""
    label: str = ""
    # 来源与备注（不进训练载荷统计，仅追溯）
    source: str = ""
    meta: dict = Field(default_factory=dict)

    def content_hash(self) -> str:
        from senta.core.hashing import stable_hash

        data = self.model_dump(mode="json")
        data.pop("sample_id", None)
        data.pop("meta", None)
        return stable_hash(data)


class FinetuneDataset(SdaEntity):
    """微调数据集：样本集合 + 内容哈希版本。"""

    dataset_id: str
    name: str
    task: str
    samples: list[FinetuneSample] = Field(default_factory=list)
    train_ratio: float = 0.8
    split_seed: str = "sda-default"
    description: str = ""
    # 归属项目（租户隔离链上的一环，D-080）；None = 部署级共享数据集
    project_id: str | None = None

    @property
    def version(self) -> str:
        """内容哈希：样本集合不变则版本不变（去重/复现基础）。"""
        from senta.core.hashing import stable_hash

        return stable_hash([s.content_hash() for s in self.samples])

    def stats(self) -> dict:
        from senta.finetune.formats import estimate_tokens

        labels: dict[str, int] = {}
        total_tokens = 0
        for s in self.samples:
            total_tokens += estimate_tokens(s)
            key = s.label if s.task == "classification" else s.task
            labels[key] = labels.get(key, 0) + 1
        return {
            "count": len(self.samples),
            "total_tokens": total_tokens,
            "avg_tokens": round(total_tokens / len(self.samples), 1) if self.samples else 0,
            "distribution": labels,
        }


class FinetuneHyperparams(BaseModel):
    """微调超参（各供应商字段不一，这里取公共子集 + 透传 extras）。"""

    epochs: int = 3
    learning_rate: float = 2e-5
    batch_size: int = 8
    extras: dict = Field(default_factory=dict)


class FinetuneArtifact(BaseModel):
    """微调产物：一条"可用模型"注册记录（D-064：不自动生效）。"""

    model_name: str
    base_model: str
    provider: str
    dataset_id: str
    dataset_version: str
    created_at: str = ""


class FinetuneJob(SdaEntity):
    """微调任务：提交即锁定数据集版本，状态由 provider 同步。"""

    job_id: str
    dataset_id: str
    dataset_version: str
    task: str
    base_model: str
    hyperparams: FinetuneHyperparams = Field(default_factory=FinetuneHyperparams)
    provider: str = "mock"
    provider_job_id: str = ""
    status: str = "pending"
    sample_count: int = 0
    error: str | None = None
    artifact: FinetuneArtifact | None = None
    metrics: dict = Field(default_factory=dict)
    # 归属项目（D-080）：同步/取消时随任务回写，防归属被状态机覆盖丢失
    project_id: str | None = None
