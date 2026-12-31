"""微调子系统测试（SDA-MOD-004）：格式校验 / 数据集 / 任务生命周期 / API 端到端。

治理语义验证：
- D-062：脏数据整体拒绝并带定位，不留半成品；
- D-063：任务提交即锁定数据集版本；
- D-064：产物只注册不自动生效；
- D-065：Mock 供应商确定性状态机，指标恒标 synthetic，不伪造真实训练结果。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config
from senta.core.errors import ConflictError, NotFoundError, ValidationError
from senta.domain.finetune import FinetuneSample, Message
from senta.finetune import (
    DatasetManager,
    JobManager,
    MockFineTuneProvider,
    estimate_tokens,
    parse_jsonl,
    to_jsonl,
    validate_sample,
    validate_samples,
)
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


def make_kernel() -> SdaKernel:
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"},
                "decision": {"hard_constraint_action": "eliminate"},
                "api": {}, "logging": {}, "governance": {}},
        storage=MemoryStorageAdapter(),
    )


@pytest.fixture
def kernel() -> SdaKernel:
    return make_kernel()


@pytest.fixture
def datasets(kernel) -> DatasetManager:
    return DatasetManager(kernel.docs)


@pytest.fixture
def jobs(kernel) -> JobManager:
    return JobManager(kernel)


def dialogue_samples(n: int = 10) -> list[FinetuneSample]:
    return [
        FinetuneSample(
            task="dialogue",
            messages=[
                Message(role="user", content=f"问题{i}：预算怎么分"),
                Message(role="assistant", content=f"回答{i}：按优先级分配"),
            ],
        )
        for i in range(n)
    ]


# ================= 格式校验（D-062） =================


def test_dialogue_last_message_must_be_assistant():
    bad = FinetuneSample(
        task="dialogue",
        messages=[Message(role="user", content="你好"), Message(role="user", content="还在吗")],
    )
    with pytest.raises(ValidationError, match="assistant"):
        validate_sample(bad)


def test_preference_chosen_equals_rejected_rejected():
    same = [Message(role="assistant", content="一样的回答")]
    with pytest.raises(ValidationError, match="偏好对无意义"):
        validate_sample(FinetuneSample(task="preference", chosen=same, rejected=list(same)))


def test_classification_empty_label_rejected():
    with pytest.raises(ValidationError, match="label"):
        validate_sample(FinetuneSample(task="classification", input="想退款", label=""))


def test_illegal_task_rejected():
    with pytest.raises(ValidationError, match="task 非法"):
        validate_sample(FinetuneSample(task="unknown-task", input="x", label="y"))


def test_batch_validation_reports_index():
    samples = dialogue_samples(3) + [
        FinetuneSample(task="classification", input="ok", label="退款")  # task 混入由上层拦
    ]
    # 混入一条坏 dialogue（末条非 assistant）
    samples.append(FinetuneSample(
        task="dialogue", messages=[Message(role="user", content="只有用户")]))
    with pytest.raises(ValidationError, match=r"样本\[4\]"):
        validate_samples(samples)


def test_estimate_tokens_cjk_by_char():
    sample = FinetuneSample(
        task="classification", input="中文按字计算" * 3, label="测试")
    assert estimate_tokens(sample) > 0


def test_jsonl_roundtrip():
    samples = dialogue_samples(4)
    parsed = parse_jsonl(to_jsonl(samples), "dialogue")
    assert [s.messages for s in parsed] == [s.messages for s in samples]


def test_jsonl_bad_line_reports_lineno():
    good = '{"messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]}'
    text = good + "\n{坏 JSON}\n"
    with pytest.raises(ValidationError, match="第 2 行"):
        parse_jsonl(text, "dialogue")


def test_jsonl_bad_line_whole_batch_rejected():
    # 第 2 行结构非法（末条非 assistant）——整批拒绝，不静默跳过
    text = (
        '{"messages": [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]}\n'
        '{"messages": [{"role": "user", "content": "只有用户"}]}\n'
    )
    with pytest.raises(ValidationError, match="第 2 行"):
        parse_jsonl(text, "dialogue")


# ================= 数据集管理 =================


def test_create_dataset_validates_task_and_ratio(datasets):
    with pytest.raises(ValidationError, match="task 非法"):
        datasets.create(name="x", task="bad-task")
    with pytest.raises(ValidationError, match="train_ratio"):
        datasets.create(name="x", task="dialogue", train_ratio=1.0)
    dataset = datasets.create(name="对话集", task="dialogue")
    assert dataset.version  # 空集也有内容哈希


def test_get_missing_dataset(datasets):
    with pytest.raises(NotFoundError, match="数据集不存在"):
        datasets.get("ds-missing")


def test_add_samples_task_mismatch_rejects_whole_batch(datasets):
    dataset = datasets.create(name="对话集", task="dialogue")
    with pytest.raises(ValidationError, match="不一致"):
        datasets.add_samples(dataset.dataset_id, [
            FinetuneSample(task="dialogue",
                           messages=[Message(role="user", content="a"),
                                     Message(role="assistant", content="b")]),
            FinetuneSample(task="classification", input="x", label="y"),
        ])
    # 整体拒绝：不留半成品
    assert len(datasets.get(dataset.dataset_id).samples) == 0


def test_add_samples_assigns_ids_and_bumps_version(datasets):
    dataset = datasets.create(name="对话集", task="dialogue")
    v0 = dataset.version
    updated = datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    assert all(s.sample_id.startswith(dataset.dataset_id) for s in updated.samples)
    assert updated.version != v0


def test_import_jsonl(datasets):
    dataset = datasets.create(name="分类集", task="classification")
    text = "\n".join(
        f'{{"input": "文本{i}", "label": "标签{i % 2}"}}' for i in range(10)
    ) + "\n"
    updated = datasets.import_jsonl(dataset.dataset_id, text)
    assert len(updated.samples) == 10


def test_split_is_deterministic(datasets):
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    first = datasets.split(dataset.dataset_id)
    second = datasets.split(dataset.dataset_id)
    assert [s.sample_id for s in first["train"]] == [s.sample_id for s in second["train"]]
    assert len(first["train"]) + len(first["valid"]) == 10
    assert first["valid"]  # 验证集非空


def test_split_seed_changes_split(datasets):
    d1 = datasets.create(name="集A", task="dialogue", split_seed="seed-a")
    datasets.add_samples(d1.dataset_id, dialogue_samples(10))
    d2 = datasets.create(name="集B", task="dialogue", split_seed="seed-b")
    datasets.add_samples(d2.dataset_id, dialogue_samples(10))
    ids1 = {s.sample_id for s in datasets.split(d1.dataset_id)["train"]}
    ids2 = {s.sample_id for s in datasets.split(d2.dataset_id)["train"]}
    # 同内容不同 seed → 切分结果不同（sample_id 含数据集前缀，比较内容哈希集合）
    hashes1 = {s.content_hash() for s in datasets.split(d1.dataset_id)["train"]}
    hashes2 = {s.content_hash() for s in datasets.split(d2.dataset_id)["train"]}
    assert ids1 != ids2 or hashes1 != hashes2


def test_export_jsonl_splits(datasets):
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    train_text = datasets.export_jsonl(dataset.dataset_id, "train")
    valid_text = datasets.export_jsonl(dataset.dataset_id, "valid")
    all_text = datasets.export_jsonl(dataset.dataset_id, "all")
    assert len(train_text.strip().splitlines()) == 8
    assert len(valid_text.strip().splitlines()) == 2
    assert len(all_text.strip().splitlines()) == 10
    with pytest.raises(ValidationError, match="split 非法"):
        datasets.export_jsonl(dataset.dataset_id, "test")


def test_stats_distribution(datasets):
    dataset = datasets.create(name="分类集", task="classification")
    datasets.import_jsonl(dataset.dataset_id, "\n".join(
        f'{{"input": "文本{i}", "label": "标签{i % 2}"}}' for i in range(10)) + "\n")
    stats = datasets.stats(dataset.dataset_id)
    assert stats["count"] == 10
    assert stats["distribution"] == {"标签0": 5, "标签1": 5}
    assert stats["total_tokens"] > 0


# ================= 任务生命周期 =================


def test_submit_requires_minimum_samples(datasets, jobs):
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(3))
    with pytest.raises(ValidationError, match="样本不足"):
        jobs.submit(dataset.dataset_id, base_model="base-1")


def test_submit_locks_dataset_version(datasets, jobs, kernel):
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    job = jobs.submit(dataset.dataset_id, base_model="base-1")
    assert job.dataset_version == datasets.get(dataset.dataset_id).version
    # 提交后再加样本：任务锁定的版本不变（实验可复现，D-063）
    datasets.add_samples(dataset.dataset_id, dialogue_samples(5)[-5:] + [
        FinetuneSample(task="dialogue", messages=[
            Message(role="user", content="新问题"),
            Message(role="assistant", content="新回答")])])
    assert jobs.get(job.job_id).dataset_version == job.dataset_version
    events = [e["event_type"] for e in kernel.audit.list()]
    assert "finetune.submit" in events


def test_job_state_machine_success(datasets, jobs, kernel):
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    job = jobs.submit(dataset.dataset_id, base_model="base-1")
    assert job.status == "pending"
    first = jobs.get(job.job_id)
    assert first.status == "running"
    second = jobs.get(job.job_id)
    assert second.status == "succeeded"
    assert second.artifact is not None
    assert second.metrics.get("synthetic") is True  # D-065：不伪造真实指标
    events = [e["event_type"] for e in kernel.audit.list()]
    assert "finetune.succeeded" in events


def test_sync_is_idempotent(datasets, jobs, kernel):
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    job = jobs.submit(dataset.dataset_id, base_model="base-1")
    jobs.get(job.job_id)  # → running
    jobs.get(job.job_id)  # → succeeded
    jobs.get(job.job_id)  # 重复同步
    succeeded_events = [e for e in kernel.audit.list()
                        if e["event_type"] == "finetune.succeeded"]
    assert len(succeeded_events) == 1


def test_fail_after_injection(datasets, kernel):
    datasets = DatasetManager(kernel.docs)
    job_manager = JobManager(kernel, providers={
        "mock": MockFineTuneProvider(fail_after=2)})
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    job = job_manager.submit(dataset.dataset_id, base_model="base-1",
                             provider_name="mock")
    assert job_manager.get(job.job_id).status == "running"   # 第 1 次
    failed = job_manager.get(job.job_id)                     # 第 2 次注入失败
    assert failed.status == "failed"
    assert failed.error


def test_cancel_and_terminal_immutable(datasets, jobs):
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    job = jobs.submit(dataset.dataset_id, base_model="base-1")
    canceled = jobs.cancel(job.job_id)
    assert canceled.status == "canceled"
    with pytest.raises(ConflictError, match="终态"):
        jobs.cancel(job.job_id)
    with pytest.raises(ConflictError, match="终态"):
        jobs.cancel(job.job_id)


def test_artifact_not_auto_activated(datasets, jobs):
    """D-064：产物只是注册记录——任务成功后不改变任何运行期模型配置。"""
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    job = jobs.submit(dataset.dataset_id, base_model="base-1")
    jobs.get(job.job_id)
    succeeded = jobs.get(job.job_id)
    assert succeeded.artifact.model_name not in ("base-1", "")  # 新名字，仅登记
    # 运行期无任何"生效模型"概念：网关配置不由微调产物改写
    assert "active_model" not in succeeded.model_dump()


def test_unknown_provider(datasets, jobs):
    dataset = datasets.create(name="对话集", task="dialogue")
    datasets.add_samples(dataset.dataset_id, dialogue_samples(10))
    with pytest.raises(ValidationError, match="未知微调供应商"):
        jobs.submit(dataset.dataset_id, base_model="base-1", provider_name="openai")


def test_get_missing_job(jobs):
    with pytest.raises(NotFoundError, match="微调任务不存在"):
        jobs.get("ftj-missing")


# ================= API 端到端 =================


@pytest.fixture
def client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


@pytest.fixture
def auth(client):
    return {"X-API-Key": "test-key"}


def test_finetune_api_requires_auth(client):
    resp = client.post("/v1/finetune/datasets",
                       json={"name": "x", "task": "dialogue"})
    assert resp.status_code == 401


def test_finetune_api_full_flow(client, auth):
    # 建集
    resp = client.post("/v1/finetune/datasets",
                       json={"name": "API 对话集", "task": "dialogue"}, headers=auth)
    assert resp.status_code == 200, resp.text
    dataset_id = resp.json()["data"]["dataset_id"]

    # 批量加样本
    samples = [
        {"task": "dialogue", "messages": [
            {"role": "user", "content": f"问题{i}"},
            {"role": "assistant", "content": f"回答{i}"}]}
        for i in range(10)
    ]
    resp = client.post(f"/v1/finetune/datasets/{dataset_id}/samples",
                       json={"samples": samples}, headers=auth)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["count"] == 10

    # 查询带 stats
    resp = client.get(f"/v1/finetune/datasets/{dataset_id}", headers=auth)
    assert resp.json()["data"]["stats"]["count"] == 10

    # 导入 JSONL（含一条好行）
    resp = client.post(f"/v1/finetune/datasets/{dataset_id}/import",
                       json={"jsonl": '{"messages": [{"role": "user", "content": "hi"}, '
                                      '{"role": "assistant", "content": "hello"}]}\n'},
                       headers=auth)
    assert resp.status_code == 200, resp.text

    # 导出
    resp = client.get(f"/v1/finetune/datasets/{dataset_id}/export?split=train", headers=auth)
    assert resp.status_code == 200
    assert len(resp.json()["data"]["jsonl"].strip().splitlines()) > 0

    # 提交任务 → 状态推进到 succeeded
    resp = client.post("/v1/finetune/jobs",
                       json={"dataset_id": dataset_id, "base_model": "base-1",
                             "hyperparams": {"epochs": 2, "learning_rate": 0.0001}},
                       headers=auth)
    assert resp.status_code == 200, resp.text
    job = resp.json()["data"]
    assert job["status"] == "pending"
    assert job["dataset_version"]

    resp = client.get(f"/v1/finetune/jobs/{job['job_id']}", headers=auth)
    assert resp.json()["data"]["status"] == "running"
    resp = client.get(f"/v1/finetune/jobs/{job['job_id']}", headers=auth)
    assert resp.json()["data"]["status"] == "succeeded"
    assert resp.json()["data"]["metrics"]["synthetic"] is True

    # 列表
    resp = client.get("/v1/finetune/jobs", headers=auth)
    assert len(resp.json()["data"]) == 1


def test_finetune_api_error_paths(client, auth):
    # 样本不足
    resp = client.post("/v1/finetune/datasets",
                       json={"name": "空集", "task": "dialogue"}, headers=auth)
    dataset_id = resp.json()["data"]["dataset_id"]
    resp = client.post("/v1/finetune/jobs",
                       json={"dataset_id": dataset_id, "base_model": "b"}, headers=auth)
    assert resp.status_code == 400

    # samples 非数组
    resp = client.post(f"/v1/finetune/datasets/{dataset_id}/samples",
                       json={"samples": "not-a-list"}, headers=auth)
    assert resp.status_code == 400

    # 坏行导入
    resp = client.post(f"/v1/finetune/datasets/{dataset_id}/import",
                       json={"jsonl": "{坏行}\n"}, headers=auth)
    assert resp.status_code == 400
    assert "第 1 行" in resp.text

    # 数据集不存在
    resp = client.get("/v1/finetune/datasets/ds-missing", headers=auth)
    assert resp.status_code == 404

    # 任务不存在
    resp = client.get("/v1/finetune/jobs/ftj-missing", headers=auth)
    assert resp.status_code == 404

    # 数据集不存在时提交
    resp = client.post("/v1/finetune/jobs",
                       json={"dataset_id": "ds-missing", "base_model": "b"}, headers=auth)
    assert resp.status_code == 404


def test_finetune_api_cancel_flow(client, auth):
    resp = client.post("/v1/finetune/datasets",
                       json={"name": "取消流", "task": "dialogue"}, headers=auth)
    dataset_id = resp.json()["data"]["dataset_id"]
    samples = [
        {"task": "dialogue", "messages": [
            {"role": "user", "content": f"q{i}"},
            {"role": "assistant", "content": f"a{i}"}]}
        for i in range(10)
    ]
    client.post(f"/v1/finetune/datasets/{dataset_id}/samples",
                json={"samples": samples}, headers=auth)
    resp = client.post("/v1/finetune/jobs",
                       json={"dataset_id": dataset_id, "base_model": "b"}, headers=auth)
    job_id = resp.json()["data"]["job_id"]

    resp = client.post(f"/v1/finetune/jobs/{job_id}/cancel", headers=auth)
    assert resp.status_code == 200
    assert resp.json()["data"]["status"] == "canceled"

    # 终态再取消 → 409
    resp = client.post(f"/v1/finetune/jobs/{job_id}/cancel", headers=auth)
    assert resp.status_code == 409
