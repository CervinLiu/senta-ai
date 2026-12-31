"""2026-11-07 只读核验所定位缺陷的修复回归测试。

复现并锁定两类问题：
1. 导入决策档案跨归属覆写：B 租户导出的档案导入 A 项目后，不得改挂 / 覆盖
   B 的原决策；B 仍能读原 ID，A 不能用原 ID 读到 B 的数据。
2. 删除项目残留审议正文：perspective_response 等审议实体必须被清除，
   审计留痕与备份恢复载体按策略保留并显式声明。

以及：导入方拿到的是一份可正常读取、且归属自己的独立副本。
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.core.config import load_config
from senta.kernel import SdaKernel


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


def _make_project(client, headers, name) -> str:
    resp = client.post("/v1/projects", json={"name": name}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["project_id"]


def _make_decision(client, headers, project_id, problem) -> str:
    resp = client.post(f"/v1/projects/{project_id}/decisions",
                       json={"problem": problem}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["decision_id"]


# ---------------------------------------------------------------- 缺陷 1：导入


def test_import_does_not_hijack_other_tenants_decision(client, tenant_a, tenant_b):
    """A 导入 B 的导出档案：B 原决策归属不变、内容不变，A 拿不到 B 的原 ID。"""
    project_b = _make_project(client, tenant_b, "B 的原始项目")
    decision_b = _make_decision(client, tenant_b, project_b, "B 的私密预算决策")
    client.patch(f"/v1/decisions/{decision_b}/context",
                 json={"options": [{"option_id": "B1", "name": "B 专属方案",
                                    "attributes": {"budget": 100}}]}, headers=tenant_b)
    exported = client.get(f"/v1/decisions/{decision_b}/export?format=json",
                          headers=tenant_b).text

    project_a = _make_project(client, tenant_a, "A 的项目")
    resp = client.post("/v1/decisions/import",
                       json={"project_id": project_a, "payload": exported}, headers=tenant_a)
    assert resp.status_code == 200, resp.text
    data = resp.json()["data"]
    assert data["status"] == "imported"
    new_id = data["decision_id"]

    # 导入生成的是新 ID，绝不是原 ID 复用
    assert new_id != decision_b
    assert data["source_decision_id"] == decision_b
    assert data["project_id"] == project_a

    # B 的原决策仍然归属 B、内容不变、B 自己可读（GET 返回 {context, result}）
    still_b = client.get(f"/v1/decisions/{decision_b}", headers=tenant_b)
    assert still_b.status_code == 200, still_b.text
    assert still_b.json()["data"]["context"]["project_id"] == project_b
    assert still_b.json()["data"]["context"]["problem"] == "B 的私密预算决策"
    # 导出文件再次比对：归属仍是 B，未被导入改挂
    reexport = client.get(f"/v1/decisions/{decision_b}/export?format=json",
                          headers=tenant_b).json()
    assert reexport["project_id"] == project_b
    assert reexport["decision"]["decision_id"] == decision_b

    # A 不能用 B 的原 ID 读到 B 的数据
    assert client.get(f"/v1/decisions/{decision_b}", headers=tenant_a).status_code == 403

    # A 拿到的是自己的、可正常读取的独立副本
    mine = client.get(f"/v1/decisions/{new_id}", headers=tenant_a)
    assert mine.status_code == 200, mine.text
    assert mine.json()["data"]["context"]["project_id"] == project_a
    assert mine.json()["data"]["context"]["problem"] == "B 的私密预算决策"


def test_import_into_deleted_project_still_works(client, tenant_a):
    """删除→再导入的恢复语义保持可用（既有 roundtrip 不被安全修复破坏）。"""
    project = _make_project(client, tenant_a, "可恢复项目")
    decision = _make_decision(client, tenant_a, project, "恢复用决策")
    exported = client.get(f"/v1/decisions/{decision}/export?format=json",
                          headers=tenant_a).text
    assert client.delete(f"/v1/projects/{project}", headers=tenant_a).status_code == 200
    resp = client.post("/v1/decisions/import",
                       json={"project_id": project, "payload": exported}, headers=tenant_a)
    assert resp.status_code == 200, resp.text
    assert resp.json()["data"]["status"] == "imported"


def test_import_rejects_missing_fields(client, tenant_a):
    """缺字段应 400 校验错误，而不是 KeyError 500。"""
    project = _make_project(client, tenant_a, "校验项目")
    assert client.post("/v1/decisions/import", json={"project_id": project},
                       headers=tenant_a).status_code == 400
    assert client.post("/v1/decisions/import", json={"payload": {}},
                       headers=tenant_a).status_code == 400


# ---------------------------------------------------------------- 缺陷 2：删除


def test_delete_project_removes_all_deliberation_bodies():
    """删除项目后，全部审议正文 kind 必须清空；审计与备份按策略保留。"""
    kernel = SdaKernel(config={"storage": {"backend": "memory"}})
    project = kernel.create_project("审议删除项目")
    pid = project.project_id

    # 直接写入与 orchestrator._KIND_* 一致的合成审议正文
    from senta.domain.entity_kinds import DELIBERATION_BODY_KINDS

    for kind in DELIBERATION_BODY_KINDS:
        kernel.docs.save(kind, f"{kind}-1", pid,
                         {"internal_id": f"{kind}-iid", "project_id": pid,
                          "content": "合成审议正文", "decision_id": "D-test"})
    # 一条主审计事件（保留轨）
    kernel.audit.record("deliberation.started", project_id=pid, entity_id="D-test")

    purge = kernel.purge_project_data(pid)
    assert purge["total"] >= len(DELIBERATION_BODY_KINDS)

    for kind in DELIBERATION_BODY_KINDS:
        assert kernel.docs.list(kind, project_id=pid, limit=10**6) == [], f"{kind} 残留"

    # 审计留痕与备份恢复载体被显式声明为保留
    assert "audit_event" in purge["retained_audit_kinds"]
    assert "deliberation_audit_event" in purge["retained_audit_kinds"]
    assert "backup" in purge["retained_recovery_kinds"]
    assert any(e["event_type"] == "deliberation.started"
               for e in kernel.audit.list(project_id=pid, limit=10**6))


def test_delete_user_data_and_delete_project_share_purge_scope():
    """两条删除路径（DELETE /projects/{id} 与 /data）清除范围一致。"""
    from senta.io.data import DataManager
    from senta.domain.entity_kinds import USER_DATA_KINDS

    for via_data_endpoint in (False, True):
        kernel = SdaKernel(config={"storage": {"backend": "memory"}})
        project = kernel.create_project("一致性删除项目")
        pid = project.project_id
        for kind in ("perspective_response", "dissent_report", "conflict_set"):
            kernel.docs.save(kind, f"{kind}-1", pid,
                             {"internal_id": f"{kind}-iid", "project_id": pid,
                              "content": "正文"})
        if via_data_endpoint:
            result = DataManager(kernel).delete_user_data(pid)
            assert result["entities_deleted"] >= 3
            assert "backup" in result["retained_recovery_kinds"]
        else:
            kernel.delete_project(pid)
        for kind in USER_DATA_KINDS:
            assert kernel.docs.list(kind, project_id=pid, limit=10**6) == [], \
                f"via_data_endpoint={via_data_endpoint}: {kind} 残留"
