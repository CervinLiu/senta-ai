"""子系统回归评估案例（SDA-DEP-003 扩充）：微调/硬件/撤销复盘/连接器审计/租户隔离。

与 `cases.py` 的决策引擎案例互补：那里锁"评分/约束/第三方案"的决策质量，
这里锁治理链与子系统契约——每个案例跑真实内核（memory 存储），
断言的是可观测行为（落库/审计/异常类型），不是内部实现。

案例约定：check(ctx) 返回失败信息列表，空列表 = 通过；
ctx 提供 make_kernel()（全新内存内核）与 make_client()（全新 API 客户端）。
"""

from __future__ import annotations

from senta.core.errors import (
    ConflictError,
    DeviceUnavailableError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from senta.domain.finetune import FinetuneSample, Message
from senta.finetune.dataset import DatasetManager
from senta.finetune.jobs import JobManager
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


def _kernel() -> SdaKernel:
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"},
                "decision": {"hard_constraint_action": "eliminate"},
                "api": {}, "logging": {}, "governance": {}},
        storage=MemoryStorageAdapter(),
    )


def _dialogue_samples(n: int, prefix: str = "") -> list[FinetuneSample]:
    return [
        FinetuneSample(
            task="dialogue",
            messages=[
                Message(role="user", content=f"{prefix}问题{i}：预算一万怎么办"),
                Message(role="assistant", content=f"{prefix}建议先列约束再评分（{i}）"),
            ],
        )
        for i in range(n)
    ]


# ================= 微调（FT） =================


def _ft_bad_dialogue_tail(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    ds = dm.create("dialogue-bad", "dialogue")
    try:
        dm.add_samples(ds.dataset_id, [FinetuneSample(
            task="dialogue",
            messages=[Message(role="user", content="只有用户消息")],
        )])
    except ValidationError:
        pass
    else:
        return ["dialogue 末条非 assistant 必须整体拒绝"]
    if dm.get(ds.dataset_id).samples:
        return ["整体拒绝后不得留半成品样本"]
    return []


def _ft_preference_identical(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    ds = dm.create("pref-bad", "preference")
    same = [Message(role="assistant", content="完全相同的回答")]
    try:
        dm.add_samples(ds.dataset_id, [FinetuneSample(
            task="preference", chosen=same, rejected=same,
        )])
    except ValidationError:
        return []
    return ["preference chosen 与 rejected 相同必须拒绝（无区分度的偏好对是噪声）"]


def _ft_classification_empty_label(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    ds = dm.create("cls-bad", "classification")
    try:
        dm.add_samples(ds.dataset_id, [FinetuneSample(
            task="classification", input="这段文本", label="",
        )])
    except ValidationError:
        return []
    return ["classification 空 label 必须拒绝"]


def _ft_jsonl_bad_line(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    ds = dm.create("jsonl-bad", "dialogue")
    text = (
        '{"task": "dialogue", "messages": ['
        '{"role": "user", "content": "第一行合法"}, '
        '{"role": "assistant", "content": "合法末条"}]}\n'
        '{"task": "dialogue", "messages": [{"role": "user", "content": "坏行：无 assistant 末条"}]}\n'
    )
    try:
        dm.import_jsonl(ds.dataset_id, text)
    except ValidationError as exc:
        if "2" not in str(exc):
            return [f"坏行报错须带行号（实际: {exc}）"]
        if dm.get(ds.dataset_id).samples:
            return ["坏行整体拒绝后不得留下第一行以外的半成品"]
        return []
    return ["JSONL 含坏行必须整体拒绝并报行号（静默跳过=给训练投毒）"]


def _ft_split_deterministic(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    ds = dm.create("split-ds", "dialogue")
    dm.add_samples(ds.dataset_id, _dialogue_samples(10))
    first = dm.split(ds.dataset_id)
    again = dm.split(ds.dataset_id)
    if [s.sample_id for s in first["train"]] != [s.sample_id for s in again["train"]]:
        return ["同 seed 同内容必须得同一切分（实验可复现）"]
    if not first["train"] or not first["valid"]:
        return ["切分后训练集与验证集均须非空"]
    # 换 seed 应得不同切分（多组对照实验）
    ds2 = dm.create("split-ds2", "dialogue", split_seed="another-seed")
    dm.add_samples(ds2.dataset_id, _dialogue_samples(10))
    other = dm.split(ds2.dataset_id)
    if [s.sample_id for s in other["train"]] == [s.sample_id for s in first["train"]]:
        return ["不同 split_seed 应得不同切分（seed 必须真的参与计算）"]
    return []


def _ft_submit_gate(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    jm = JobManager(kernel)
    ds = dm.create("too-small", "dialogue")
    dm.add_samples(ds.dataset_id, _dialogue_samples(7))
    try:
        jm.submit(ds.dataset_id, "base-model")
    except ValidationError:
        return []
    return ["样本 < 8 必须拒训（宁缺毋滥）"]


def _ft_version_lock(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    jm = JobManager(kernel)
    ds = dm.create("lock-ds", "dialogue")
    dm.add_samples(ds.dataset_id, _dialogue_samples(8))
    job = jm.submit(ds.dataset_id, "base-model")
    locked = job.dataset_version
    # 提交后再改数据集：任务锁定的版本不得跟随变化
    dm.add_samples(ds.dataset_id, _dialogue_samples(4, prefix="追加"))
    if jm.get(job.job_id).dataset_version != locked:
        return ["任务提交后数据集再变，dataset_version 必须保持锁定（实验可复现）"]
    return []


def _ft_artifact_not_auto_effective(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    jm = JobManager(kernel)
    ds = dm.create("artifact-ds", "dialogue")
    dm.add_samples(ds.dataset_id, _dialogue_samples(8))
    job = jm.submit(ds.dataset_id, "base-model")
    jm.get(job.job_id)   # running
    done = jm.get(job.job_id)  # succeeded + artifact
    if str(done.status) != "succeeded":
        return [f"Mock 状态机第二次同步应 succeeded，实际 {done.status}"]
    if done.artifact is None or not done.artifact.model_name:
        return ["succeeded 必须登记 artifact（model_name）"]
    if done.metrics.get("synthetic") is not True:
        return ["mock metrics 恒带 synthetic=True（不伪造真实训练指标）"]
    # 产物只注册不自动生效：不得出现任何"路由已切换"类审计
    routing_events = [
        e for e in kernel.audit.list()
        if "routing" in e["event_type"] or "route" in e["event_type"]
    ]
    if routing_events:
        return ["微调产物只注册不自动生效，不得静默改写运行期路由"]
    return []


def _ft_mock_state_machine(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    dm = DatasetManager(kernel.docs)
    jm = JobManager(kernel)
    ds = dm.create("sm-ds", "dialogue")
    dm.add_samples(ds.dataset_id, _dialogue_samples(8))
    job = jm.submit(ds.dataset_id, "base-model")
    first = jm.get(job.job_id)
    second = jm.get(job.job_id)
    if str(first.status) != "running":
        return [f"Mock 第一次同步应 running，实际 {first.status}"]
    if str(second.status) != "succeeded":
        return [f"Mock 第二次同步应 succeeded，实际 {second.status}"]
    return []


# ================= 硬件（HW） =================


def _hw_reading_synthetic_deterministic(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    bridge = ctx["make_hardware"](kernel)
    bridge.connect("env-sensor-01")
    r1 = bridge.read("env-sensor-01", "temperature")
    if r1.quality != "synthetic":
        return [f"mock 读数 quality 必须为 synthetic（演示数据不冒充真实采集），实际 {r1.quality}"]
    # 确定性语义：全新连接器按同一读取序列必得同一串读数（步进 = base + delta × step）
    fresh = ctx["make_hardware"](ctx["make_kernel"]())
    fresh.connect("env-sensor-01")
    r1_again = fresh.read("env-sensor-01", "temperature")
    if r1_again.value != r1.value:
        return ["同序列首读必须可复现（确定性传输）"]
    r2 = bridge.read("env-sensor-01", "temperature")
    if r2.value == r1.value:
        return ["mock 读数应按步进变化（模拟活传感器，非恒定值）"]
    return []


def _hw_fault_injection(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    bridge = ctx["make_hardware"](kernel)
    bridge.connect("env-sensor-01")
    device = bridge.get_device("env-sensor-01")
    device.fault = "offline"
    try:
        bridge.read("env-sensor-01", "temperature")
    except DeviceUnavailableError:
        events = [e for e in kernel.audit.list() if e["event_type"] == "device.read_failed"]
        if not events:
            return ["失败读数必须留痕审计（不可静默）"]
        return []
    return ["fault=offline 注入后读数必须抛 DeviceUnavailableError"]


def _hw_command_requires_connect(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    bridge = ctx["make_hardware"](kernel)
    try:
        bridge.command("gate-controller-01", "open_gate")
    except DeviceUnavailableError:
        return []
    return ["未连接设备下发指令必须抛 DeviceUnavailableError（503 语义）"]


def _hw_command_confirmation_gate(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    bridge = ctx["make_hardware"](kernel)
    bridge.connect("gate-controller-01")  # medium 风险：需人工确认
    try:
        bridge.command("gate-controller-01", "open_gate")
    except PermissionDeniedError:
        pass
    else:
        return ["中风险设备指令未经确认必须被阻断"]
    cmd = bridge.command("gate-controller-01", "open_gate", approved=True)
    if str(cmd.status) != "acked":
        return [f"确认后指令应 acked，实际 {cmd.status}"]
    return []


def _hw_command_idempotent_replay(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    bridge = ctx["make_hardware"](kernel)
    bridge.connect("display-01")
    key = "eval-idem-1"
    first = bridge.command("display-01", "set_display",
                           params={"text": "推荐方案A"}, idempotency_key=key)
    second = bridge.command("display-01", "set_display",
                            params={"text": "推荐方案A"}, idempotency_key=key)
    if not second.receipt.get("idempotent_replay"):
        return ["同幂等键第二次指令必须标记 idempotent_replay（不二次执行）"]
    if str(first.status) != "acked":
        return [f"首次指令应 acked，实际 {first.status}"]
    return []


def _hw_device_is_connector(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    bridge = ctx["make_hardware"](kernel)
    manifest = bridge._registry.get("hw-env-sensor-01")
    if manifest.provider != "internal":
        return ["内置模拟设备连接器 provider 必须为 internal（competition 下豁免）"]
    return []


# ================= 撤销与复盘（AGT） =================


def _evaluated(kernel) -> tuple[str, str]:
    """建项目 → 决策 → 选项/偏好 → 评估 → 计划，返回 (decision_id, plan_id)。"""
    from senta.domain.context import Option, Preference

    project = kernel.create_project("评估子系统项目")
    decision = kernel.create_decision(project.project_id, "选方案")
    kernel.update_decision_context(decision.decision_id, {
        "options": [
            Option(option_id="O1", name="A",
                   attributes={"budget": 4000, "value": 60, "risk": 20,
                               "feasibility": 90, "weeks": 2}),
            Option(option_id="O2", name="B",
                   attributes={"budget": 9000, "value": 90, "risk": 40,
                               "feasibility": 80, "weeks": 3}),
        ],
        "preferences": [
            Preference(preference_id="P1", dimension="value", weight=0.5, direction="max"),
            Preference(preference_id="P2", dimension="cost", weight=0.5, direction="min"),
        ],
    })
    kernel.evaluate_decision(decision.decision_id)
    plan = kernel.create_plan(decision.decision_id, "评估计划", tasks=[
        {"title": "任务一", "owner_kind": "human", "risk_level": "low"},
        {"title": "任务二", "owner_kind": "human", "risk_level": "medium"},
    ])
    return decision.decision_id, plan.plan_id


def _agt_revoke_pending_with_trail(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    decision_id, plan_id = _evaluated(kernel)
    kernel.revoke_task(plan_id, "T01", reason="需求变更", revoked_by="alice")
    task = next(t for t in kernel.get_plan(plan_id).tasks if t.task_id == "T01")
    if str(task.status) != "revoked":
        return [f"撤销后状态应为 revoked，实际 {task.status}"]
    if task.revoke_reason != "需求变更" or task.revoked_by != "alice":
        return ["撤销必须留痕 reason + revoked_by（绝不禁默撤销）"]
    events = [e for e in kernel.audit.list() if e["event_type"] == "task.revoked"]
    if len(events) != 1 or events[0]["payload"]["reason"] != "需求变更":
        return ["撤销必须落 task.revoked 审计且只落一次"]
    return []


def _agt_revoke_running_conflict(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    from senta.agent import MockExecutor

    _, plan_id = _evaluated(kernel)
    kernel.execute_task(plan_id, "T01", MockExecutor())
    try:
        kernel.revoke_task(plan_id, "T01", reason="想撤")
    except ConflictError:
        return []
    return ["running 任务不可撤销（已产生副作用只能走补偿路径）"]


def _agt_retrospect_snapshot_and_writeback(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    decision_id, plan_id = _evaluated(kernel)
    result = kernel.get_result(decision_id)
    retrospect = kernel.create_retrospect(
        decision_id, plan_id=plan_id,
        actual_outcome="succeeded",
        actual_result="按计划完成，参与人数达标",
        lessons=["预算约束设置合理"],
        rating=4,
    )
    if retrospect.expected.get("reproducible_hash") != result.reproducible_hash:
        return ["复盘 expected 必须快照自 DecisionResult（防事后改写预期）"]
    if retrospect.expected.get("option_id") != result.recommended_option_id:
        return ["复盘 expected.option_id 必须与当时推荐一致"]
    context = kernel.get_decision(decision_id)
    if retrospect.retrospect_id not in context.retrospect_ids:
        return ["复盘必须只追加回写决策上下文 retrospect_ids"]
    listed = kernel.list_retrospects(decision_id)
    if len(listed) != 1 or listed[0].retrospect_id != retrospect.retrospect_id:
        return ["复盘必须可按决策检索"]
    return []


def _agt_retrospect_unknown_decision(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    try:
        kernel.create_retrospect("D-NOPE", actual_outcome="x")
    except NotFoundError:
        return []
    return ["对不存在的决策复盘必须 404"]


# ================= 连接器审计（CON） =================


def _con_invoke_audited(ctx) -> list[str]:
    client = ctx["make_client"]()
    auth = ctx["auth"]
    kernel = client.app.state.kernel
    resp = client.post("/v1/connectors/mock-notifier/invoke",
                       json={"payload": {"message": "评估调用"},
                             "scopes": ["notify:internal"]},
                       headers=auth)
    if resp.status_code != 200:
        return [f"invoke 应成功，实际 {resp.status_code}: {resp.text}"]
    events = [e for e in kernel.audit.list() if e["event_type"] == "connector.invoked"]
    if len(events) != 1:
        return [f"invoke 必须落 connector.invoked 审计，实际 {len(events)} 条"]
    payload = events[0]["payload"]
    if payload.get("status") != "succeeded":
        return ["审计须记录调用状态"]
    if "attempts" not in payload or "idempotent_replay" not in payload:
        return ["审计须记录尝试次数与幂等重放标记（外部副作用出口可追问）"]
    return []


def _con_idempotent_replay_audited(ctx) -> list[str]:
    client = ctx["make_client"]()
    auth = ctx["auth"]
    kernel = client.app.state.kernel
    body = {"payload": {"message": "幂等评估"}, "scopes": ["notify:internal"],
            "idempotency_key": "eval-con-1"}
    client.post("/v1/connectors/mock-notifier/invoke", json=body, headers=auth)
    resp = client.post("/v1/connectors/mock-notifier/invoke", json=body, headers=auth)
    if not resp.json()["data"].get("idempotent_replay"):
        return ["同幂等键重放必须返回 idempotent_replay=True（不二次执行）"]
    events = [e for e in kernel.audit.list() if e["event_type"] == "connector.invoked"]
    replays = [e for e in events if e["payload"].get("idempotent_replay")]
    if not replays:
        return ["幂等重放也必须在审计中显式可辨"]
    return []


def _con_compensate_audited(ctx) -> list[str]:
    client = ctx["make_client"]()
    auth = ctx["auth"]
    kernel = client.app.state.kernel
    resp = client.post("/v1/connectors/mock-notifier/invoke",
                       json={"payload": {"message": "待补偿"}, "scopes": ["notify:internal"]},
                       headers=auth)
    receipt = resp.json()["data"]
    resp = client.post("/v1/connectors/mock-notifier/compensate",
                       json={"receipt": receipt}, headers=auth)
    if resp.status_code != 200:
        return [f"compensate 应成功，实际 {resp.status_code}: {resp.text}"]
    events = [e for e in kernel.audit.list() if e["event_type"] == "connector.compensated"]
    if len(events) != 1:
        return [f"compensate 必须落 connector.compensated 审计，实际 {len(events)} 条"]
    return []


# ================= 租户隔离（TEN） =================


def _ten_list_filtered(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    kernel.create_project("甲租户项目", tenant_id="tenant-a")
    kernel.create_project("乙租户项目", tenant_id="tenant-b")
    a = kernel.list_projects(tenant_id="tenant-a")
    b = kernel.list_projects(tenant_id="tenant-b")
    if [p.name for p in a] != ["甲租户项目"] or [p.name for p in b] != ["乙租户项目"]:
        return ["list_projects 必须按租户过滤（B 看不到 A 的项目）"]
    return []


def _ten_default_compat(ctx) -> list[str]:
    kernel = ctx["make_kernel"]()
    project = kernel.create_project("无头项目")  # 不传 tenant_id
    if project.tenant_id != "default":
        return [f"缺省租户应为 default，实际 {project.tenant_id}"]
    default = kernel.list_projects(tenant_id="default")
    if not any(p.project_id == project.project_id for p in default):
        return ["缺省租户项目必须能按 default 检索到（向后兼容）"]
    return []


SUBSYSTEM_CASES: list[dict] = [
    # ---- 微调 ----
    {"id": "FT-01", "name": "dialogue 末条非 assistant 整体拒绝", "category": "微调",
     "check": _ft_bad_dialogue_tail},
    {"id": "FT-02", "name": "preference chosen=rejected 拒绝", "category": "微调",
     "check": _ft_preference_identical},
    {"id": "FT-03", "name": "classification 空 label 拒绝", "category": "微调",
     "check": _ft_classification_empty_label},
    {"id": "FT-04", "name": "JSONL 坏行整体拒绝带行号", "category": "微调",
     "check": _ft_jsonl_bad_line},
    {"id": "FT-05", "name": "切分确定性：同 seed 同切分、异 seed 异切分", "category": "微调",
     "check": _ft_split_deterministic},
    {"id": "FT-06", "name": "样本不足拒训（<8）", "category": "微调",
     "check": _ft_submit_gate},
    {"id": "FT-07", "name": "提交即锁 dataset_version", "category": "微调",
     "check": _ft_version_lock},
    {"id": "FT-08", "name": "产物只注册不自动生效 + metrics synthetic", "category": "微调",
     "check": _ft_artifact_not_auto_effective},
    {"id": "FT-09", "name": "Mock 供应商确定性状态机", "category": "微调",
     "check": _ft_mock_state_machine},
    # ---- 硬件 ----
    {"id": "HW-01", "name": "mock 读数 synthetic 且确定性", "category": "硬件",
     "check": _hw_reading_synthetic_deterministic},
    {"id": "HW-02", "name": "fault 注入读数失败且留痕", "category": "硬件",
     "check": _hw_fault_injection},
    {"id": "HW-03", "name": "未连接设备指令 503 语义", "category": "硬件",
     "check": _hw_command_requires_connect},
    {"id": "HW-04", "name": "中风险指令确认门", "category": "硬件",
     "check": _hw_command_confirmation_gate},
    {"id": "HW-05", "name": "指令幂等重放不二次执行", "category": "硬件",
     "check": _hw_command_idempotent_replay},
    {"id": "HW-06", "name": "设备即连接器（internal provider）", "category": "硬件",
     "check": _hw_device_is_connector},
    # ---- 撤销与复盘 ----
    {"id": "AGT-01", "name": "撤销 pending 任务留痕+审计", "category": "执行治理",
     "check": _agt_revoke_pending_with_trail},
    {"id": "AGT-02", "name": "running 任务不可撤销", "category": "执行治理",
     "check": _agt_revoke_running_conflict},
    {"id": "AGT-03", "name": "复盘预期快照+回写+检索", "category": "执行治理",
     "check": _agt_retrospect_snapshot_and_writeback},
    {"id": "AGT-04", "name": "不存在决策复盘 404", "category": "执行治理",
     "check": _agt_retrospect_unknown_decision},
    # ---- 连接器审计 ----
    {"id": "CON-01", "name": "invoke 落审计（状态/尝试/幂等标记）", "category": "连接器",
     "check": _con_invoke_audited},
    {"id": "CON-02", "name": "幂等重放审计显式可辨", "category": "连接器",
     "check": _con_idempotent_replay_audited},
    {"id": "CON-03", "name": "compensate 落审计", "category": "连接器",
     "check": _con_compensate_audited},
    # ---- 租户隔离 ----
    {"id": "TEN-01", "name": "项目列表按租户过滤", "category": "租户隔离",
     "check": _ten_list_filtered},
    {"id": "TEN-02", "name": "缺省租户 default 兼容", "category": "租户隔离",
     "check": _ten_default_compat},
]


def run_subsystem_evaluation(ctx_factory) -> dict:
    """运行全部子系统案例，返回通过率与失败详情。"""
    passed, failures = 0, []
    for case in SUBSYSTEM_CASES:
        try:
            problems = case["check"](ctx_factory())
        except Exception as exc:  # 案例运行异常也算失败
            problems = [f"异常: {type(exc).__name__}: {exc}"]
        if problems:
            failures.append({"case": case["id"], "failures": problems})
        else:
            passed += 1
    return {
        "total": len(SUBSYSTEM_CASES),
        "passed": passed,
        "failures": failures,
    }
