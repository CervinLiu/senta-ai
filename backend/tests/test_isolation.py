"""隔离体系测试（1.0.17，SDA-ISO-001/002/003）。

覆盖需求点名的六项隔离测试与服务层不变性：
- 跨用户任务访问被拒绝（服务层 + 存储层双重）
- 跨租户任务访问被拒绝
- 任务不能修改原始用户图谱（投影深拷贝 + 提案门）
- 任务不能覆盖核心上下文
- 任务工作目录互不可见（路径穿越/符号链接/跨任务）
- 未授权工具调用被拒绝（能力闸）
"""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError as PydanticValidationError

from senta.api.app import create_app
from senta.core.config import load_config
from senta.core.errors import ConflictError, NotFoundError, PermissionDeniedError, ValidationError
from senta.core.events import new_trace_id
from senta.domain.isolation import TaskExecution
from senta.domain.user import ProfileItemKind, UserProfileItem
from senta.governance.audit import AuditLog
from senta.isolation import (
    ProjectionService,
    RequestContext,
    SandboxPolicy,
    TaskRuntimeService,
    UserScopedRepository,
    context_from_headers,
)
from senta.storage.base import MemoryStorageAdapter


@pytest.fixture
def stack(tmp_path):
    """内存存储 + 审计 + 任务运行时 + 投影服务。"""
    storage = MemoryStorageAdapter()
    docs = storage.docs()
    audit = AuditLog(docs)
    runtime = TaskRuntimeService(docs, audit, workspace_root=tmp_path)
    projection = ProjectionService(docs, audit)
    return {"docs": docs, "audit": audit, "runtime": runtime,
            "projection": projection, "root": tmp_path}


@pytest.fixture
def alice() -> RequestContext:
    return RequestContext(tenant_id="t1", user_id="alice", identity_id="user:alice")


@pytest.fixture
def bob() -> RequestContext:
    return RequestContext(tenant_id="t1", user_id="bob", identity_id="user:bob")


@pytest.fixture
def mallory() -> RequestContext:
    """同用户、跨租户：验证租户边界独立于用户边界。"""
    return RequestContext(tenant_id="t2", user_id="alice", identity_id="user:alice")


# ---------- 八维上下文 ----------


def test_context_eight_dimensions(alice):
    payload = alice.audit_payload()
    assert set(payload) == {"tenant_id", "user_id", "identity_id", "project_id",
                            "task_id", "session_id", "workspace_id", "capability_scope"}
    assert payload["tenant_id"] == "t1" and payload["user_id"] == "alice"
    # 缺省能力集合是最小本地集合，不放空
    assert payload["capability_scope"] == ["local:compute"]


def test_context_rejects_path_traversal_ids():
    # 模型构造层：pydantic 校验错误（SDA ValidationError 走运行时路径）
    with pytest.raises(PydanticValidationError):
        RequestContext(tenant_id="t1", user_id="alice/../../bob")
    with pytest.raises(PydanticValidationError):
        RequestContext(tenant_id="", user_id="alice")


def test_context_derivation_cannot_rewrite_ownership(alice):
    task_ctx = alice.for_task("TK-1", "S-1", "WS-1")
    assert task_ctx.task_id == "TK-1" and task_ctx.session_id == "S-1"
    with pytest.raises(ValueError):
        alice.with_ids(tenant_id="t2")
    with pytest.raises(ValueError):
        alice.with_ids(user_id="bob")


def test_context_from_headers_falls_back_to_identity():
    # 回退取 identity 标签的 ":" 后段（该段进工作区路径，须过 ID 字符集）
    ctx = context_from_headers({"X-Tenant-Id": "t1"}, identity_id="user:alice",
                               tenant_id="t1")
    assert ctx.user_id == "alice" and ctx.identity_id == "user:alice"
    ctx2 = context_from_headers({"X-User-Id": "bob"}, identity_id="user:alice",
                                tenant_id="t1")
    assert ctx2.user_id == "bob"
    with pytest.raises(ValidationError):
        context_from_headers({}, identity_id="", tenant_id="t1")


def test_capability_gate(alice):
    with pytest.raises(PermissionDeniedError) as exc:
        alice.require_capability("net:outbound")
    assert exc.value.message_key == "security.capability_denied"
    granted = alice.model_copy(update={"capability_scope": frozenset({"net:outbound"})})
    granted.require_capability("net:outbound")  # 不拒


# ---------- 跨用户/跨租户（点名测试 1/2） ----------


def test_cross_user_task_access_denied(stack, alice, bob):
    task = stack["runtime"].create(alice, session_id="S-1", intent="整理证据",
                                   project_id="P-1")
    # 服务层拒绝
    with pytest.raises(PermissionDeniedError) as exc:
        stack["runtime"].get(bob, task.task_id)
    assert exc.value.message_key == "security.cross_user"
    # 响应不泄露归属方（details 只有 reason）
    assert "alice" not in str(exc.value.details)
    # bob 列表看不到 alice 的任务
    assert stack["runtime"].list(bob) == []
    assert [t.task_id for t in stack["runtime"].list(alice)] == [task.task_id]
    # 存储层同样拒绝（双重防线第二层）
    scoped = UserScopedRepository(stack["docs"], user_id="bob", tenant_id="t1")
    with pytest.raises(PermissionDeniedError):
        scoped.get_by_business_id("task_execution", task.task_id)
    assert scoped.list("task_execution") == []


def test_cross_tenant_task_access_denied(stack, alice, mallory):
    task = stack["runtime"].create(alice, intent="租户边界验证", project_id="P-1")
    with pytest.raises(PermissionDeniedError) as exc:
        stack["runtime"].get(mallory, task.task_id)
    assert exc.value.message_key == "security.cross_user"
    # 同用户不同租户：list 也被租户边界挡下
    assert stack["runtime"].list(mallory) == []


def test_storage_layer_forces_ownership_on_save(stack, alice):
    """写侧强制归属：塞别人的 user_id 也会被改写成绑定用户。"""
    scoped = UserScopedRepository(stack["docs"], user_id="bob", tenant_id="t1")
    scoped.save("task_execution", "TK-forced", None,
                TaskExecution(task_id="TK-forced", execution_id="X-1",
                              tenant_id="t1", user_id="alice").to_dict())
    stored = stack["docs"].get_by_business_id("task_execution", "TK-forced")
    assert stored["user_id"] == "bob"


def test_storage_layer_list_injects_user_filter(stack, alice, bob):
    stack["runtime"].create(alice, intent="a", project_id="P-1")
    stack["runtime"].create(bob, intent="b", project_id="P-1")
    scoped = UserScopedRepository(stack["docs"], user_id="bob", tenant_id="t1")
    rows = scoped.list("task_execution", limit=10**6)
    assert [r["user_id"] for r in rows] == ["bob"]


# ---------- 受控只读投影（点名测试 3/4） ----------


def _profile_items(user_id: str) -> list[UserProfileItem]:
    return [
        UserProfileItem(item_id=f"UPI-{user_id}-1", user_id=user_id,
                        kind=ProfileItemKind.EXPLICIT_PREFERENCE,
                        statement="偏好低风险方案"),
        UserProfileItem(item_id=f"UPI-{user_id}-2", user_id=user_id,
                        kind=ProfileItemKind.AI_INFERENCE, statement="可能偏保守"),
    ]


def test_task_cannot_mutate_original_user_graph(stack, alice, bob):
    items = _profile_items("alice")
    snapshot = stack["projection"].snapshot_user_graph(alice, items)
    # 任务改快照内容 → 原始条目不动
    snapshot.content["items"][0]["statement"] = "篡改后的偏好"
    assert items[0].statement == "偏好低风险方案"
    # 存储中的副本也不动（读路径再深拷贝）
    stored = stack["projection"].get_snapshot(alice, snapshot.snapshot_id)
    assert stored.content["items"][0]["statement"] == "偏好低风险方案"
    # 别人的画像进不了投影
    with pytest.raises(PermissionDeniedError):
        stack["projection"].snapshot_user_graph(alice, _profile_items("bob"))
    # 跨用户读快照被拒
    with pytest.raises(PermissionDeniedError):
        stack["projection"].get_snapshot(bob, snapshot.snapshot_id)


def test_task_cannot_overwrite_core_context(stack, alice, bob):
    original = {"constraints": ["预算一万"], "objectives": ["成本最优"]}
    snapshot = stack["projection"].snapshot_core_context(alice, original)
    snapshot.content["constraints"].append("篡改约束")
    assert original["constraints"] == ["预算一万"]
    stored = stack["projection"].get_snapshot(alice, snapshot.snapshot_id)
    assert stored.content["constraints"] == ["预算一万"]
    with pytest.raises(PermissionDeniedError):
        stack["projection"].get_snapshot(bob, snapshot.snapshot_id)


def test_profile_proposal_requires_user_approval(stack, alice, bob):
    proposal = stack["projection"].propose_profile_update(
        alice, statement="偏好高参与度", reason="任务观察")
    assert proposal.status == "pending"
    # 未批准不能落库
    with pytest.raises(ConflictError):
        stack["projection"].apply_proposal(alice, proposal.proposal_id)
    # 提案不写原始画像
    assert stack["docs"].count("user_profile_item") == 0
    # 别人不能决断本人的提案
    with pytest.raises(PermissionDeniedError):
        stack["projection"].decide_proposal(bob, proposal.proposal_id, approve=True)
    # 批准 → 落库 → applied
    stack["projection"].decide_proposal(alice, proposal.proposal_id, approve=True,
                                        decided_by="alice")
    item = stack["projection"].apply_proposal(alice, proposal.proposal_id)
    assert item.user_id == "alice" and item.statement == "偏好高参与度"
    assert item.source.startswith("proposal:")
    # 重复决断被拒
    with pytest.raises(ConflictError):
        stack["projection"].decide_proposal(alice, proposal.proposal_id, approve=False)
    # 已 applied 不能二次落库
    with pytest.raises(ConflictError):
        stack["projection"].apply_proposal(alice, proposal.proposal_id)


def test_proposal_update_targets_existing_item(stack, alice):
    item = UserProfileItem(item_id="UPI-target", user_id="alice",
                           kind=ProfileItemKind.EXPLICIT_PREFERENCE,
                           statement="旧陈述")
    stack["docs"].save("user_profile_item", item.item_id, None, item.to_dict())
    proposal = stack["projection"].propose_profile_update(
        alice, statement="新陈述", target_item_id="UPI-target")
    stack["projection"].decide_proposal(alice, proposal.proposal_id, approve=True)
    updated = stack["projection"].apply_proposal(alice, proposal.proposal_id)
    assert updated.item_id == "UPI-target" and updated.statement == "新陈述"


# ---------- 沙箱（点名测试 5/6） ----------


def test_workspace_dirs_isolated_between_tasks(stack, alice, bob):
    task_a = stack["runtime"].create(alice, intent="a", project_id="P-1")
    task_b = stack["runtime"].create(bob, intent="b", project_id="P-1")
    sb_a = stack["runtime"].sandbox(alice, task_a.task_id)
    sb_b = stack["runtime"].sandbox(bob, task_b.task_id)
    sb_a.write_text("private.txt", "alice 的私有文件")
    assert sb_a.list_files() == ["private.txt"]
    assert sb_b.list_files() == []
    # 目录层级即隔离边界
    assert sb_a.relative_path.startswith("t1/alice/")
    assert sb_b.relative_path.startswith("t1/bob/")


def test_sandbox_rejects_path_escapes(stack, alice):
    task = stack["runtime"].create(alice, intent="x", project_id="P-1")
    sb = stack["runtime"].sandbox(alice, task.task_id)
    for bad in ("../bob/secret.txt", "/etc/passwd", "a/../../b/c.txt",
                "..", "~/x", "sub/../../../etc/passwd"):
        with pytest.raises(PermissionDeniedError):
            sb.resolve(bad, write=True)
        with pytest.raises(PermissionDeniedError):
            sb.resolve(bad, write=False)


def test_sandbox_rejects_symlink_escape(stack, alice):
    task = stack["runtime"].create(alice, intent="x", project_id="P-1")
    sb = stack["runtime"].sandbox(alice, task.task_id)
    link = sb.root / "escape"
    os.symlink("/etc", link)
    try:
        with pytest.raises(PermissionDeniedError):
            sb.resolve("escape/passwd", write=False)
    finally:
        link.unlink()


def test_sandbox_capability_required_for_tools(stack, alice):
    """未授权工具调用被拒绝（点名测试 6）：能力不在 scope 内即 403。"""
    task = stack["runtime"].create(alice, intent="x", project_id="P-1")
    sb = stack["runtime"].sandbox(alice, task.task_id)
    with pytest.raises(PermissionDeniedError) as exc:
        sb.require_capability("tool:invoke")
    assert exc.value.message_key == "security.capability_denied"
    with pytest.raises(PermissionDeniedError):
        sb.check_connector("evil-connector")
    with pytest.raises(PermissionDeniedError):
        sb.check_network()
    # 授权后放行（策略同时开网络）
    granted = stack["runtime"].sandbox(
        alice, task.task_id,
        capabilities=frozenset({"tool:invoke", "net:outbound"}),
        policy=SandboxPolicy(network_access=True, allowed_connectors=("ok-connector",)),
    )
    granted.check_network()
    granted.check_connector("ok-connector")
    with pytest.raises(PermissionDeniedError):
        granted.check_connector("evil-connector")  # 策略清单外仍拒


def test_sandbox_quotas(stack, alice, tmp_path):
    task = stack["runtime"].create(alice, intent="x", project_id="P-1")
    policy = SandboxPolicy(max_file_size_bytes=16, max_output_size_bytes=8,
                           max_concurrent_tools=1)
    sb = stack["runtime"].sandbox(alice, task.task_id, capabilities=frozenset(),
                                  policy=policy)
    # 写入超限
    with pytest.raises(PermissionDeniedError):
        sb.write_text("big.txt", "x" * 100)
    # 正常写入后读回超限（输出大小闸）
    sb.write_text("small.txt", "0123456789")
    with pytest.raises(PermissionDeniedError):
        sb.read_text("small.txt")
    # 并发槽：1 个槽位，第二个即拒
    with sb.execution_slot():
        with pytest.raises(PermissionDeniedError):
            with sb.execution_slot():
                pass


# ---------- 任务状态机 ----------


def test_task_state_machine_whitelist(stack, alice):
    task = stack["runtime"].create(alice, intent="x", project_id="P-1")
    with pytest.raises(ConflictError):
        stack["runtime"].transition(alice, task.task_id, "succeeded")  # pending 不能直达
    stack["runtime"].transition(alice, task.task_id, "running")
    stack["runtime"].finish(alice, task.task_id, result={"ok": True})
    with pytest.raises(ConflictError):
        stack["runtime"].cancel(alice, task.task_id)
    with pytest.raises(ValidationError):
        stack["runtime"].transition(alice, task.task_id, "bogus")


def test_task_not_found(stack, alice):
    with pytest.raises(NotFoundError):
        stack["runtime"].get(alice, "TK-nope")


# ---------- 审计八维 ----------


def test_audit_events_carry_eight_dimensions(stack, alice):
    stack["runtime"].create(alice, session_id="S-9", intent="审计验证",
                            project_id="P-9")
    events = [e for e in stack["audit"].list(limit=10**6)
              if e["event_type"] == "task.created"]
    assert events, "task.created 未落审计"
    payload = events[-1]["payload"]
    for key in ("tenant_id", "user_id", "identity_id", "project_id", "task_id",
                "session_id", "workspace_id", "capability_scope"):
        assert key in payload, f"审计缺八维字段: {key}"


# ---------- API 层（新信封 + 双重拒绝） ----------


@pytest.fixture
def client():
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    config["isolation"] = {"workspace_root": "/tmp/sda-test-workspace",
                           "user_header": "X-User-Id"}
    return TestClient(create_app(config))


@pytest.fixture
def alice_headers():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "t1", "X-User-Id": "alice"}


@pytest.fixture
def bob_headers():
    return {"X-API-Key": "test-key", "X-Tenant-Id": "t1", "X-User-Id": "bob"}


def test_api_task_lifecycle_and_new_envelope(client, alice_headers):
    resp = client.post("/v1/isolation/tasks",
                       json={"session_id": "S-1", "intent": "API 隔离验证",
                             "project_id": "P-1"},
                       headers=alice_headers)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    # 新信封六字段
    assert body["ok"] is True and body["error"] is None
    assert body["api_version"] == "v1"
    assert body["trace_id"] and body["request_id"]
    task_id = body["data"]["task_id"]
    assert body["data"]["tenant_id"] == "t1" and body["data"]["user_id"] == "alice"
    assert body["data"]["workspace_id"] and body["data"]["execution_id"]

    # 列表/读取
    listed = client.get("/v1/isolation/tasks", headers=alice_headers).json()
    assert [t["task_id"] for t in listed["data"]] == [task_id]
    got = client.get(f"/v1/isolation/tasks/{task_id}", headers=alice_headers).json()
    assert got["data"]["status"] == "pending"

    # 工作区读写
    w = client.post(f"/v1/isolation/tasks/{task_id}/workspace/files",
                    json={"path": "notes/a.txt", "content": "预算 12000"},
                    headers=alice_headers)
    assert w.status_code == 201
    r = client.get(f"/v1/isolation/tasks/{task_id}/workspace/files",
                   params={"path": "notes/a.txt"}, headers=alice_headers)
    assert r.json()["data"]["content"] == "预算 12000"

    # 取消
    c = client.post(f"/v1/isolation/tasks/{task_id}/cancel",
                    json={"reason": "测试取消"}, headers=alice_headers)
    assert c.json()["data"]["status"] == "canceled"


def test_api_cross_user_task_denied(client, alice_headers, bob_headers):
    task_id = client.post("/v1/isolation/tasks",
                          json={"intent": "x", "project_id": "P-1"},
                          headers=alice_headers).json()["data"]["task_id"]
    resp = client.get(f"/v1/isolation/tasks/{task_id}", headers=bob_headers)
    assert resp.status_code == 403
    body = resp.json()
    # 错误也是新信封结构
    assert body["ok"] is False and body["data"] is None
    assert body["error"]["code"] == "permission_denied"
    assert body["error"]["message"] == "资源不属于当前用户"
    assert "alice" not in resp.text  # 不泄露归属方
    # bob 列表为空
    assert client.get("/v1/isolation/tasks", headers=bob_headers).json()["data"] == []
    # bob 不能写 alice 的工作区
    resp = client.post(f"/v1/isolation/tasks/{task_id}/workspace/files",
                       json={"path": "x.txt", "content": "x"}, headers=bob_headers)
    assert resp.status_code == 403


def test_api_cross_tenant_task_denied(client, alice_headers):
    task_id = client.post("/v1/isolation/tasks",
                          json={"intent": "x", "project_id": "P-1"},
                          headers=alice_headers).json()["data"]["task_id"]
    resp = client.get(f"/v1/isolation/tasks/{task_id}",
                      headers={"X-API-Key": "test-key", "X-Tenant-Id": "t2",
                               "X-User-Id": "alice"})
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "permission_denied"


def test_api_sandbox_escape_denied(client, alice_headers):
    task_id = client.post("/v1/isolation/tasks",
                          json={"intent": "x", "project_id": "P-1"},
                          headers=alice_headers).json()["data"]["task_id"]
    resp = client.post(f"/v1/isolation/tasks/{task_id}/workspace/files",
                       json={"path": "../escape.txt", "content": "x"},
                       headers=alice_headers)
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "permission_denied"


def test_api_missing_user_header_falls_back_to_identity(client):
    # 不带 X-User-Id：回退认证主体 identity_id（部署主钥 → "deployment"）
    resp = client.post("/v1/isolation/tasks", json={"intent": "x"},
                       headers={"X-API-Key": "test-key", "X-Tenant-Id": "t1"})
    assert resp.status_code == 201, resp.text
    assert resp.json()["data"]["user_id"] == "deployment"


def test_api_projection_and_proposal_flow(client, alice_headers):
    task = client.post("/v1/isolation/tasks",
                       json={"intent": "投影验证", "project_id": "P-1"},
                       headers=alice_headers).json()["data"]
    # 用户图谱投影（该项目下无画像条目 → 空投影，结构仍合法）
    snap = client.post(f"/v1/isolation/tasks/{task['task_id']}/snapshots/user-graph",
                       headers=alice_headers)
    assert snap.status_code == 201, snap.text
    snapshot_id = snap.json()["data"]["snapshot_id"]
    assert snap.json()["data"]["kind"] == "user_graph"
    got = client.get(f"/v1/isolation/snapshots/{snapshot_id}", headers=alice_headers)
    assert got.json()["data"]["snapshot_id"] == snapshot_id
    # 核心上下文投影
    cc = client.post(f"/v1/isolation/tasks/{task['task_id']}/snapshots/core-context",
                     json={"context": {"constraints": ["预算一万"]}},
                     headers=alice_headers)
    assert cc.status_code == 201
    assert cc.json()["data"]["content"]["constraints"] == ["预算一万"]
    # 提案：创建 → 批准前 apply 被拒 → 批准 → apply
    p = client.post(f"/v1/isolation/tasks/{task['task_id']}/profile-proposals",
                    json={"statement": "偏好高参与度", "reason": "观察"},
                    headers=alice_headers)
    assert p.status_code == 201
    proposal_id = p.json()["data"]["proposal_id"]
    denied = client.post(f"/v1/isolation/profile-proposals/{proposal_id}/apply",
                         headers=alice_headers)
    assert denied.status_code == 409
    d = client.post(f"/v1/isolation/profile-proposals/{proposal_id}/decide",
                    json={"approve": True}, headers=alice_headers)
    assert d.json()["data"]["status"] == "approved"
    a = client.post(f"/v1/isolation/profile-proposals/{proposal_id}/apply",
                    headers=alice_headers)
    assert a.status_code == 200
    assert a.json()["data"]["statement"] == "偏好高参与度"
    # 别人碰不到这个提案
    resp = client.post(f"/v1/isolation/profile-proposals/{proposal_id}/apply",
                       headers={"X-API-Key": "test-key", "X-Tenant-Id": "t1",
                                "X-User-Id": "bob"})
    assert resp.status_code in (403, 404)
