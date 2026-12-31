"""租户隔离 API 测试（SDA-DATA-003 / D-080）：跨租户 403、同租户放行、归属不被状态机覆盖。

口径：
- 跨租户访问一律 403（permission_denied），不用 404——但响应体不得泄露资源是否存在；
- 归属链：实体文档的 project_id → project.tenant_id == X-Tenant-Id 头（缺省 default）；
- finetune：project_id=None 为部署级共享（任何租户可见），有归属的仅本租户可见；
- 状态机推进（add_samples / _sync / cancel）不得把 project 归属冲成全局。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config


@pytest.fixture
def client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


@pytest.fixture
def tenant_a():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "tenant-a"}


@pytest.fixture
def tenant_b():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "tenant-b"}


def _make_project(client, headers, name="租户项目") -> str:
    resp = client.post("/v1/projects", json={"name": name}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["project_id"]


def _make_decision(client, headers, project_id: str) -> str:
    resp = client.post(f"/v1/projects/{project_id}/decisions",
                       json={"problem": "租户隔离验证：预算一万选方案"}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["decision_id"]


def _dialogue_samples(count: int = 8) -> list[dict]:
    return [
        {"task": "dialogue",
         "messages": [{"role": "user", "content": f"预算一万怎么办（场景 {i}）"},
                      {"role": "assistant", "content": "先列硬约束，再加权评分"}]}
        for i in range(count)
    ]


# ---------- 决策链 ----------


def test_cross_tenant_decision_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的决策项目")
    decision_id = _make_decision(client, tenant_a, project_id)

    # 同租户放行（对照组，防"永远 403"的假阳性）
    assert client.get(f"/v1/decisions/{decision_id}", headers=tenant_a).status_code == 200
    # 跨租户 403 且响应体不泄露资源标识
    resp = client.get(f"/v1/decisions/{decision_id}", headers=tenant_b)
    assert resp.status_code == 403
    assert decision_id not in resp.text
    # 读路径（评估/导出/版本/回滚）同样拦截
    assert client.post(f"/v1/decisions/{decision_id}/evaluate", headers=tenant_b).status_code == 403
    assert client.get(f"/v1/decisions/{decision_id}/export", headers=tenant_b).status_code == 403
    assert client.get(f"/v1/decisions/{decision_id}/versions", headers=tenant_b).status_code == 403
    # 写路径（改上下文/模拟/自决/审批/复盘）同样拦截
    assert client.patch(f"/v1/decisions/{decision_id}/context",
                        json={"_comment": "x"}, headers=tenant_b).status_code == 403
    assert client.post(f"/v1/decisions/{decision_id}/simulate",
                       json={"changes": {}}, headers=tenant_b).status_code == 403
    assert client.post(f"/v1/decisions/{decision_id}/review",
                       json={"outcome": "succeeded"}, headers=tenant_b).status_code == 403
    assert client.get(f"/v1/decisions/{decision_id}/retrospects",
                      headers=tenant_b).status_code == 403
    # 项目级列表也按租户过滤
    resp = client.get(f"/v1/projects/{project_id}/decisions", headers=tenant_b)
    assert resp.status_code == 403
    # 他租户根本看不到这个项目
    resp = client.get("/v1/projects", headers=tenant_b)
    assert project_id not in [p["project_id"] for p in resp.json()["data"]]


def test_cross_tenant_create_decision_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的只读项目")
    resp = client.post(f"/v1/projects/{project_id}/decisions",
                       json={"problem": "越权建决策"}, headers=tenant_b)
    assert resp.status_code == 403
    assert project_id not in resp.text


def test_cross_tenant_plan_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的计划项目")
    decision_id = _make_decision(client, tenant_a, project_id)
    client.post(f"/v1/decisions/{decision_id}/evaluate", headers=tenant_a)
    resp = client.post(f"/v1/decisions/{decision_id}/plan", headers=tenant_a)
    assert resp.status_code == 200, resp.text
    plan_id = resp.json()["data"]["plan_id"]

    assert client.get(f"/v1/plans/{plan_id}", headers=tenant_a).status_code == 200
    resp = client.get(f"/v1/plans/{plan_id}", headers=tenant_b)
    assert resp.status_code == 403
    assert plan_id not in resp.text
    # 执行/撤销/任务更新全部拦截
    assert client.post(f"/v1/tasks/{plan_id}/T01/execute",
                       json={"executor": "mock"}, headers=tenant_b).status_code == 403
    assert client.post(f"/v1/plans/{plan_id}/tasks/T01/revoke",
                       json={"reason": "越权"}, headers=tenant_b).status_code == 403
    assert client.post(f"/v1/plans/{plan_id}/tasks",
                       json={"tasks": []}, headers=tenant_b).status_code == 403


# ---------- 证据链 ----------


def test_cross_tenant_evidence_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的证据项目")
    resp = client.post(
        f"/v1/projects/{project_id}/evidence",
        files={"file": ("notes.txt", "拓展报价：预算 12000 元".encode("utf-8"),
                        "text/plain")},
        data={"title": "报价单"},
        headers=tenant_a,
    )
    assert resp.status_code == 200, resp.text
    evidence_id = resp.json()["data"]["evidence_id"]

    assert client.get(f"/v1/evidence/{evidence_id}", headers=tenant_a).status_code == 200
    resp = client.get(f"/v1/evidence/{evidence_id}", headers=tenant_b)
    assert resp.status_code == 403
    assert evidence_id not in resp.text
    assert client.delete(f"/v1/evidence/{evidence_id}", headers=tenant_b).status_code == 403
    # 越权上传也拒（项目都不属于他）
    resp = client.post(
        f"/v1/projects/{project_id}/evidence",
        files={"file": ("evil.txt", b"x", "text/plain")},
        headers=tenant_b,
    )
    assert resp.status_code == 403


# ---------- 画像链 ----------


def test_cross_tenant_profile_item_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的画像项目")
    resp = client.post(f"/v1/projects/{project_id}/profile/items",
                       json={"kind": "explicit_preference", "statement": "偏好高参与度"},
                       headers=tenant_a)
    assert resp.status_code == 200, resp.text
    item_id = resp.json()["data"]["item_id"]

    assert client.get(f"/v1/profile/items/{item_id}", headers=tenant_a).status_code == 200
    resp = client.get(f"/v1/profile/items/{item_id}", headers=tenant_b)
    assert resp.status_code == 403
    assert item_id not in resp.text
    # 营销授权是敏感写操作，越权必须拒
    assert client.post(f"/v1/profile/items/{item_id}/marketing-authorization",
                       json={"allowed": True}, headers=tenant_b).status_code == 403
    assert client.get(f"/v1/projects/{project_id}/profile/items",
                      headers=tenant_b).status_code == 403


# ---------- 审议链 ----------


def test_cross_tenant_deliberation_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的审议项目")
    decision_id = _make_decision(client, tenant_a, project_id)
    resp = client.post(f"/v1/decisions/{decision_id}/deliberations",
                       json={"title": "租户隔离审议"}, headers=tenant_a)
    assert resp.status_code == 200, resp.text
    deliberation_id = resp.json()["data"]["deliberation_id"]

    assert client.get(f"/v1/deliberations/{deliberation_id}", headers=tenant_a).status_code == 200
    resp = client.get(f"/v1/deliberations/{deliberation_id}", headers=tenant_b)
    assert resp.status_code == 403
    assert deliberation_id not in resp.text
    # 视角档案同样按租户隔离
    resp = client.get(f"/v1/projects/{project_id}/perspectives", headers=tenant_b)
    assert resp.status_code == 403


# ---------- 自动化链 ----------


def test_cross_tenant_automation_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的自动化项目")
    resp = client.post("/v1/automations", json={
        "project_id": project_id,
        "name": "租户隔离自动化",
        "trigger": {"kind": "schedule", "spec": {"interval_seconds": 3600}},
        "action": {"kind": "notify"},
    }, headers=tenant_a)
    assert resp.status_code == 200, resp.text
    automation_id = resp.json()["data"]["automation_id"]

    assert client.patch(f"/v1/automations/{automation_id}",
                        json={"action": "pause"}, headers=tenant_a).status_code == 200
    resp = client.patch(f"/v1/automations/{automation_id}",
                        json={"action": "pause"}, headers=tenant_b)
    assert resp.status_code == 403
    assert automation_id not in resp.text
    resp = client.get(f"/v1/automations/{automation_id}/runs", headers=tenant_b)
    assert resp.status_code == 403


def test_automation_tick_is_limited_to_request_tenant(client, tenant_a, tenant_b):
    """一个租户的 HTTP tick 不得触发或回显另一个租户的自动化。"""
    project_a = _make_project(client, tenant_a, "A 的 tick 项目")
    project_b = _make_project(client, tenant_b, "B 的 tick 项目")
    ids = {}
    for project_id, headers, label in ((project_a, tenant_a, "A"), (project_b, tenant_b, "B")):
        created = client.post("/v1/automations", json={
            "project_id": project_id,
            "name": f"{label} 的通知",
            "trigger": {"kind": "schedule", "spec": {"interval_seconds": 60}},
            "action": {"kind": "notify"},
        }, headers=headers)
        assert created.status_code == 200, created.text
        ids[label] = created.json()["data"]["automation_id"]

    ticked = client.post("/v1/automations/tick", headers=tenant_a)
    assert ticked.status_code == 200, ticked.text
    assert [run["automation_id"] for run in ticked.json()["data"]] == [ids["A"]]
    # B 的规则保持从未触发；否则 tick 已造成跨租户副作用。
    b = client.get(f"/v1/automations/{ids['B']}/runs", headers=tenant_b)
    assert b.status_code == 200
    assert b.json()["data"] == []


# ---------- 数据管理链（导出/删除/备份/恢复） ----------


def test_cross_tenant_data_management_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的数据项目")
    assert client.get(f"/v1/projects/{project_id}/export", headers=tenant_a).status_code == 200
    assert client.get(f"/v1/projects/{project_id}/export", headers=tenant_b).status_code == 403
    assert client.delete(f"/v1/projects/{project_id}/data", headers=tenant_b).status_code == 403
    resp = client.post(f"/v1/projects/{project_id}/backups", json={"label": "隔离验证"},
                       headers=tenant_a)
    assert resp.status_code == 200, resp.text
    backup_id = resp.json()["data"]["backup_id"]
    # 跨租户恢复必须 403（备份 ID 含项目 ID，响应体不得回显）
    resp = client.post(f"/v1/backups/{backup_id}/restore", json={}, headers=tenant_b)
    assert resp.status_code == 403
    assert backup_id not in resp.text
    # 同租户可恢复
    assert client.post(f"/v1/backups/{backup_id}/restore", json={},
                       headers=tenant_a).status_code == 200


# ---------- 微调链 ----------


def test_cross_tenant_finetune_dataset_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的微调项目")
    resp = client.post("/v1/finetune/datasets",
                       json={"name": "隔离数据集", "task": "dialogue",
                             "project_id": project_id}, headers=tenant_a)
    assert resp.status_code == 200, resp.text
    dataset_id = resp.json()["data"]["dataset_id"]

    assert client.get(f"/v1/finetune/datasets/{dataset_id}", headers=tenant_a).status_code == 200
    resp = client.get(f"/v1/finetune/datasets/{dataset_id}", headers=tenant_b)
    assert resp.status_code == 403
    assert dataset_id not in resp.text
    assert client.post(f"/v1/finetune/datasets/{dataset_id}/samples",
                       json={"samples": _dialogue_samples(1)}, headers=tenant_b).status_code == 403
    assert client.get(f"/v1/finetune/datasets/{dataset_id}/export",
                      headers=tenant_b).status_code == 403
    # 越权建数据集（项目不属于他）同样拒
    resp = client.post("/v1/finetune/datasets",
                       json={"name": "越权集", "task": "dialogue",
                             "project_id": project_id}, headers=tenant_b)
    assert resp.status_code == 403


def test_finetune_list_only_shows_own_and_shared(client, tenant_a, tenant_b):
    project_a = _make_project(client, tenant_a, "A 的微调列表项目")
    project_b = _make_project(client, tenant_b, "B 的微调列表项目")
    for pid, name in ((project_a, "A 私有集"), (project_b, "B 私有集")):
        resp = client.post("/v1/finetune/datasets",
                           json={"name": name, "task": "dialogue", "project_id": pid},
                           headers=tenant_a if pid == project_a else tenant_b)
        assert resp.status_code == 200, resp.text
    # 部署级共享集（无 project_id）：任何租户可见
    resp = client.post("/v1/finetune/datasets",
                       json={"name": "共享基线集", "task": "dialogue"}, headers=tenant_a)
    assert resp.status_code == 200, resp.text

    resp = client.get("/v1/finetune/datasets", headers=tenant_a)
    names = {d["name"] for d in resp.json()["data"]}
    assert names == {"A 私有集", "共享基线集"}  # 看不到 B 私有集
    resp = client.get("/v1/finetune/datasets", headers=tenant_b)
    names = {d["name"] for d in resp.json()["data"]}
    assert names == {"B 私有集", "共享基线集"}
    # 按项目过滤 + 越权项目 403
    resp = client.get("/v1/finetune/datasets", params={"project_id": project_a},
                      headers=tenant_a)
    assert {d["name"] for d in resp.json()["data"]} == {"A 私有集"}
    resp = client.get("/v1/finetune/datasets", params={"project_id": project_a},
                      headers=tenant_b)
    assert resp.status_code == 403


def test_finetune_job_cross_tenant_forbidden(client, tenant_a, tenant_b):
    project_id = _make_project(client, tenant_a, "A 的微调任务项目")
    resp = client.post("/v1/finetune/datasets",
                       json={"name": "任务隔离集", "task": "dialogue",
                             "project_id": project_id}, headers=tenant_a)
    dataset_id = resp.json()["data"]["dataset_id"]
    resp = client.post(f"/v1/finetune/datasets/{dataset_id}/samples",
                       json={"samples": _dialogue_samples()}, headers=tenant_a)
    assert resp.status_code == 200, resp.text
    resp = client.post("/v1/finetune/jobs",
                       json={"dataset_id": dataset_id, "base_model": "demo-base",
                             "project_id": project_id}, headers=tenant_a)
    assert resp.status_code == 200, resp.text
    job_id = resp.json()["data"]["job_id"]

    assert client.get(f"/v1/finetune/jobs/{job_id}", headers=tenant_a).status_code == 200
    resp = client.get(f"/v1/finetune/jobs/{job_id}", headers=tenant_b)
    assert resp.status_code == 403
    assert job_id not in resp.text
    assert client.post(f"/v1/finetune/jobs/{job_id}/cancel",
                       json={}, headers=tenant_b).status_code == 403
    # 任务列表同样隔离
    resp = client.get("/v1/finetune/jobs", headers=tenant_b)
    assert job_id not in [j["job_id"] for j in resp.json()["data"]]


# ---------- 内核层：归属不被状态机覆盖 ----------


def test_finetune_attribution_survives_state_machine(client, tenant_a):
    """add_samples/_sync/cancel 全程保留 project 归属与审计归因（D-080 防覆盖）。"""
    from senta.domain.finetune import FinetuneSample, Message
    from senta.finetune import DatasetManager, JobManager

    kernel = client.app.state.kernel
    project = kernel.create_project("归属保持项目", tenant_id="tenant-a")
    dm = DatasetManager(kernel.docs)
    jm = JobManager(kernel)
    ds = dm.create("归属保持集", "dialogue", project_id=project.project_id)
    dm.add_samples(ds.dataset_id, [
        FinetuneSample(
            task="dialogue",
            messages=[Message(role="user", content=f"场景 {i}"),
                      Message(role="assistant", content="先列硬约束")],
        )
        for i in range(8)
    ])
    # 加样本后归属仍在（旧实现用 None 覆盖）
    assert dm.get(ds.dataset_id).project_id == project.project_id
    scoped = kernel.docs.list("finetune_dataset", project_id=project.project_id, limit=10**6)
    assert [d["dataset_id"] for d in scoped] == [ds.dataset_id]

    job = jm.submit(ds.dataset_id, "demo-base", project_id=project.project_id)
    jm.get(job.job_id)   # → running
    done = jm.get(job.job_id)  # → succeeded（_sync 落库+审计）
    assert done.status == "succeeded"
    # 同步后存储层归属仍在（按项目可查）
    scoped = kernel.docs.list("finetune_job", project_id=project.project_id, limit=10**6)
    assert [d["job_id"] for d in scoped] == [job.job_id]
    # 终态审计带项目归因（可按项目回放）
    succeeded = [e for e in kernel.audit.list(limit=10**6)
                 if e["event_type"] == "finetune.succeeded"]
    assert succeeded and succeeded[-1]["project_id"] == project.project_id


def test_same_name_dataset_no_cross_tenant_collision(client, tenant_a, tenant_b):
    """确定性业务 ID 必须含租户作用域（D-080）：同名数据集跨租户不得碰撞互覆。"""
    resp_a = client.post("/v1/finetune/datasets",
                         json={"name": "同名数据集", "task": "dialogue",
                               "project_id": _make_project(client, tenant_a, "A 碰撞项目")},
                         headers=tenant_a)
    resp_b = client.post("/v1/finetune/datasets",
                         json={"name": "同名数据集", "task": "dialogue",
                               "project_id": _make_project(client, tenant_b, "B 碰撞项目")},
                         headers=tenant_b)
    assert resp_a.status_code == 200 and resp_b.status_code == 200
    id_a, id_b = resp_a.json()["data"]["dataset_id"], resp_b.json()["data"]["dataset_id"]
    assert id_a != id_b  # 碰撞即互覆：get_by_business_id 只返回最后保存者
    # 各自加样本，互不串数据
    client.post(f"/v1/finetune/datasets/{id_a}/samples",
                json={"samples": _dialogue_samples(1)}, headers=tenant_a)
    client.post(f"/v1/finetune/datasets/{id_b}/samples",
                json={"samples": _dialogue_samples(2)}, headers=tenant_b)
    got_a = client.get(f"/v1/finetune/datasets/{id_a}", headers=tenant_a).json()["data"]
    got_b = client.get(f"/v1/finetune/datasets/{id_b}", headers=tenant_b).json()["data"]
    assert len(got_a["samples"]) == 1 and len(got_b["samples"]) == 2


def test_default_tenant_compat(client):
    """缺省租户头 = default：不带头的既有客户端行为不变。"""
    resp = client.post("/v1/projects", json={"name": "缺省租户项目"},
                       headers={"X-API-Key": "test-key"})
    assert resp.status_code == 200
    assert resp.json()["data"]["tenant_id"] == "default"
    # 缺省头可访问自己的项目
    project_id = resp.json()["data"]["project_id"]
    resp = client.get(f"/v1/projects/{project_id}", headers={"X-API-Key": "test-key"})
    assert resp.status_code == 200
    # 换租户头即 403
    resp = client.get(f"/v1/projects/{project_id}",
                      headers={"X-API-Key": "test-key", "X-Tenant-Id": "other"})
    assert resp.status_code == 403
