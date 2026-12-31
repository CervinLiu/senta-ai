"""用户画像服务与 API 测试（SDA-CONV-003）。

覆盖清单：
 1 创建与查询   2 五类分层   3 置信度边界   4 创建禁营销授权   5 授权/撤销流程
 6 推测与未知禁授权   7 软删除/恢复/审计   7b 审计事件项目隔离   8 editable 锁定
 9 未知字段拒绝
10 规则提取（含否定守卫） 11 提取去重与上限  12 管线挂接  13 SQLite 隔离（F-09 回归）
14 摘要统计  15 API roundtrip + 401  16 API 门禁  17 提取端点
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from senta.conversation import (
    ConversationPipeline,
    ProfileService,
    default_user_id,
    extract_profile_items,
)
from senta.core.errors import NotFoundError, ValidationError
from senta.kernel import SdaKernel


# ---------- 夹具 ----------

@pytest.fixture()
def kernel() -> SdaKernel:
    return SdaKernel(config={"storage": {"backend": "memory"}})


@pytest.fixture()
def service(kernel) -> ProfileService:
    return ProfileService(kernel)


@pytest.fixture()
def project(kernel):
    return kernel.create_project("画像测试项目", "SDA-CONV-003")


@pytest.fixture()
def other_project(kernel):
    """另一个项目：验证画像治理审计事件的项目隔离。"""
    return kernel.create_project("另一个画像项目", "SDA-CONV-003-other")


@pytest.fixture()
def client() -> TestClient:
    from senta.api.app import create_app
    from senta.core.config import load_config

    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


@pytest.fixture()
def auth(client):
    return {"X-API-Key": "test-key"}


@pytest.fixture()
def api_project(client, auth) -> str:
    resp = client.post("/v1/projects", json={"name": "画像 API 项目"}, headers=auth)
    assert resp.status_code == 200, resp.text
    return resp.json()["data"]["project_id"]


def _add(service: ProfileService, project_id: str, **kwargs):
    kwargs.setdefault("user_id", default_user_id(project_id))
    kwargs.setdefault("statement", "我喜欢安静的场合")
    kwargs.setdefault("kind", "explicit_preference")
    return service.add_item(project_id=project_id, **kwargs)


# ---------- 1 创建与查询 ----------

def test_create_and_query_items(service, project):
    item = _add(service, project.project_id, source="api:user", confidence=0.8)
    assert item.item_id.startswith("UP-")
    assert item.deleted is False
    assert item.editable is True
    assert item.marketing_use_allowed is False
    assert item.source == "api:user"
    assert item.confidence == 0.8

    fetched = service.get_item(item.item_id)
    assert fetched.item_id == item.item_id
    assert str(fetched.kind) == "explicit_preference"

    listed = service.list_items(project.project_id)
    assert [i.item_id for i in listed] == [item.item_id]

    with pytest.raises(NotFoundError):
        service.get_item("UP-不存在")


# ---------- 2 五类分层 ----------

def test_five_kinds(service, project):
    kinds = ["explicit_preference", "stable_tendency", "current_state", "ai_inference", "unknown"]
    created = [
        _add(service, project.project_id, kind=kind, statement=f"第{index}条")
        for index, kind in enumerate(kinds)
    ]
    assert [str(i.kind) for i in created] == kinds
    assert len(service.list_items(project.project_id)) == 5


# ---------- 3 置信度边界 ----------

def test_confidence_bounds(service, project):
    with pytest.raises(ValidationError):
        _add(service, project.project_id, confidence=1.5)
    with pytest.raises(ValidationError):
        _add(service, project.project_id, confidence=-0.1)
    with pytest.raises(ValidationError):
        _add(service, project.project_id, statement="   ")  # 空陈述


# ---------- 4 创建不得开启营销授权 ----------

def test_marketing_gate_on_create(service, project):
    with pytest.raises(ValidationError):
        _add(service, project.project_id, marketing_use_allowed=True)


# ---------- 5 授权/撤销流程 ----------

def test_marketing_authorization_flow(service, project, kernel):
    item = _add(service, project.project_id)
    # PATCH 直接置真必须拒绝
    with pytest.raises(ValidationError):
        service.update_item(item.item_id, {"marketing_use_allowed": True})
    # 专用授权端点置真并留审计（审计事件随项目落链）
    authorized = service.set_marketing_authorization(item.item_id, True)
    assert authorized.marketing_use_allowed is True
    events = kernel.audit.list(project_id=project.project_id, limit=10**6)
    assert any(
        e.get("event_type") == "profile.marketing_authorized"
        and e.get("entity_id") == item.item_id
        for e in events
    )
    # PATCH 撤销允许
    revoked = service.update_item(item.item_id, {"marketing_use_allowed": False})
    assert revoked.marketing_use_allowed is False
    events = kernel.audit.list(project_id=project.project_id, limit=10**6)
    assert any(e.get("event_type") == "profile.marketing_revoked" for e in events)


# ---------- 6 推测与未知不得授权营销 ----------

def test_marketing_forbidden_for_inference_and_unknown(service, project):
    for kind in ("ai_inference", "unknown"):
        item = _add(service, project.project_id, kind=kind, statement=f"推测{kind}")
        with pytest.raises(ValidationError):
            service.set_marketing_authorization(item.item_id, True)


# ---------- 7 软删除/恢复/审计 ----------

def test_soft_delete_restore_and_audit(service, project, kernel):
    item = _add(service, project.project_id)
    deleted = service.delete_item(item.item_id)
    assert deleted.deleted is True
    assert service.list_items(project.project_id) == []
    assert len(service.list_items(project.project_id, include_deleted=True)) == 1
    restored = service.restore_item(item.item_id)
    assert restored.deleted is False
    assert len(service.list_items(project.project_id)) == 1

    event_types = {
        e.get("event_type")
        for e in kernel.audit.list(project_id=project.project_id, limit=10**6)
    }
    assert {"profile.item_created", "profile.item_deleted", "profile.item_restored"} <= event_types

    # 删除后授权必须拒绝
    service.delete_item(item.item_id)
    with pytest.raises(ValidationError):
        service.set_marketing_authorization(item.item_id, True)


# ---------- 7b 审计事件随项目隔离 ----------

def test_audit_events_are_project_scoped(service, project, kernel, other_project):
    """画像治理事件带 project_id：项目审计链可回放，且不泄漏到其他项目。"""
    item = _add(service, project.project_id)
    service.delete_item(item.item_id)
    own = kernel.audit.list(project_id=project.project_id, limit=10**6)
    own_types = {e.get("event_type") for e in own}
    assert {"profile.item_created", "profile.item_deleted"} <= own_types
    assert all(e.get("project_id") == project.project_id for e in own)
    other = kernel.audit.list(project_id=other_project.project_id, limit=10**6)
    assert all(e.get("entity_id") != item.item_id for e in other)


# ---------- 8 editable 锁定 ----------

def test_editable_lock(service, project):
    locked = _add(service, project.project_id, editable=False, statement="系统锁定项")
    with pytest.raises(ValidationError):
        service.update_item(locked.item_id, {"statement": "改"})


# ---------- 9 未知字段拒绝 ----------

def test_unknown_field_rejected(service, project):
    item = _add(service, project.project_id)
    with pytest.raises(ValidationError):
        service.update_item(item.item_id, {"user_id": "U-别人"})
    with pytest.raises(ValidationError):
        service.update_item(item.item_id, {"deleted": True})
    # kind 升级（AI 推测 → 明确偏好）允许且留痕
    inferred = _add(service, project.project_id, kind="ai_inference", statement="推测项")
    upgraded = service.update_item(inferred.item_id, {"kind": "explicit_preference"})
    assert str(upgraded.kind) == "explicit_preference"


# ---------- 10 规则提取 ----------

def test_rule_extraction():
    items = extract_profile_items("我更喜欢安静的场合。我通常早睡。我现在在准备答辩。我还没想好预算。", max_items=5)
    kinds = [i["kind"] for i in items]
    assert kinds == ["explicit_preference", "stable_tendency", "current_state", "unknown"]
    assert all(0 < i["confidence"] <= 0.7 for i in items)
    # 否定守卫：否定句不当偏好收录
    assert extract_profile_items("我不喜欢排队等位。") == []
    # 上限：最多 3 条
    many = extract_profile_items("我喜欢a。我喜欢b。我喜欢c。我喜欢d。")
    assert len(many) == 3
    # 无关文本无候选
    assert extract_profile_items("今天天气不错") == []


# ---------- 11 提取去重与上限 ----------

def test_record_extracted_dedup(service, project):
    created = service.record_extracted(
        project_id=project.project_id,
        user_id=default_user_id(project.project_id),
        items=[
            {"kind": "explicit_preference", "statement": "我更喜欢安静的场合", "confidence": 0.7},
            {"kind": "explicit_preference", "statement": "我更喜欢安静的场合", "confidence": 0.7},
        ],
        source_prefix="conversation:M-1",
    )
    assert len(created) == 1
    assert created[0].source == "conversation:M-1"
    again = service.record_extracted(
        project_id=project.project_id,
        user_id=default_user_id(project.project_id),
        items=[{"kind": "explicit_preference", "statement": "我更喜欢安静的场合", "confidence": 0.7}],
    )
    assert again == []


# ---------- 12 管线挂接 ----------

def test_pipeline_hook(kernel, service):
    project = kernel.create_project("管线画像项目")
    conversation = kernel.create_conversation(project.project_id, title="t")
    pipeline = ConversationPipeline(kernel, profile_service=service)
    reply = pipeline.handle_message(
        conversation.conversation_id, "我更喜欢安静的场合。预算一万元以内。", use_model=False
    )
    assert reply.profile_changes == ["profile:+1"]
    items = service.list_items(project.project_id)
    assert len(items) == 1
    assert items[0].source.startswith("conversation:M-")
    assert str(items[0].kind) == "explicit_preference"
    # 同一句话重复陈述不重复建项（按归一化陈述去重）
    reply2 = pipeline.handle_message(conversation.conversation_id, "我更喜欢安静的场合。", use_model=False)
    assert reply2.profile_changes == []
    assert len(service.list_items(project.project_id)) == 1
    # 不同陈述新建一项
    reply3 = pipeline.handle_message(conversation.conversation_id, "我通常早睡。", use_model=False)
    assert reply3.profile_changes == ["profile:+1"]
    assert len(service.list_items(project.project_id)) == 2
    # 未装配画像服务时不报错、无变更
    plain = ConversationPipeline(kernel)
    reply4 = plain.handle_message(conversation.conversation_id, "我偏爱靠窗的位置。", use_model=False)
    assert reply4.profile_changes == []


# ---------- 13 SQLite 隔离（F-09 回归：双存储都必须有 filters 测试） ----------

def test_sqlite_isolation(tmp_path):
    config = {
        "storage": {
            "backend": "sqlite",
            "db_url": f"sqlite:///{tmp_path / 'profile.db'}",
            "object_dir": str(tmp_path / "objects"),
        }
    }
    kernel = SdaKernel(config=config)
    service = ProfileService(kernel)
    p1 = kernel.create_project("项目一")
    p2 = kernel.create_project("项目二")
    _add(service, p1.project_id, statement="项目一的偏好")
    _add(service, p2.project_id, statement="项目二的偏好")
    _add(service, p2.project_id, kind="current_state", statement="项目二的状态")
    assert len(service.list_items(p1.project_id)) == 1
    assert len(service.list_items(p2.project_id)) == 2
    assert len(service.list_items(p2.project_id, kind="current_state")) == 1
    assert len(service.list_items(p2.project_id, kind="explicit_preference")) == 1
    # 删除项目级联清理画像项
    kernel.delete_project(p1.project_id)
    assert service.list_items(p1.project_id, include_deleted=True) == []


# ---------- 14 摘要统计 ----------

def test_summary(service, project):
    _add(service, project.project_id, statement="偏好一")
    _add(service, project.project_id, kind="ai_inference", statement="推测一")
    _add(service, project.project_id, kind="ai_inference", statement="推测二")
    summary = service.summarize(project.project_id, user_id=default_user_id(project.project_id))
    assert summary["total"] == 3
    assert summary["by_kind"]["明确偏好"] == 1
    assert summary["by_kind"]["AI 推测"] == 2
    assert summary["pending_confirmation"] == 2
    assert summary["marketing_authorized"] == 0


# ---------- 15 API roundtrip ----------

def test_profile_api_roundtrip(client, auth, api_project):
    resp = client.post(f"/v1/projects/{api_project}/profile/items", json={
        "kind": "explicit_preference", "statement": "我喜欢安静的场合", "confidence": 0.8,
    }, headers=auth)
    assert resp.status_code == 200, resp.text
    item_id = resp.json()["data"]["item_id"]

    resp = client.get(f"/v1/projects/{api_project}/profile/items", headers=auth)
    assert len(resp.json()["data"]["items"]) == 1

    resp = client.get(f"/v1/profile/items/{item_id}", headers=auth)
    assert resp.json()["data"]["statement"] == "我喜欢安静的场合"

    resp = client.patch(f"/v1/profile/items/{item_id}",
                        json={"confidence": 0.9}, headers=auth)
    assert resp.json()["data"]["confidence"] == 0.9

    resp = client.delete(f"/v1/profile/items/{item_id}", headers=auth)
    assert resp.json()["data"]["deleted"] is True
    resp = client.get(f"/v1/projects/{api_project}/profile/items", headers=auth)
    assert resp.json()["data"]["items"] == []

    resp = client.post(f"/v1/profile/items/{item_id}/restore", headers=auth)
    assert resp.json()["data"]["deleted"] is False

    resp = client.post(f"/v1/profile/items/{item_id}/marketing-authorization",
                       json={"allowed": True}, headers=auth)
    assert resp.json()["data"]["marketing_use_allowed"] is True
    resp = client.post(f"/v1/profile/items/{item_id}/marketing-authorization",
                       json={"allowed": False}, headers=auth)
    assert resp.json()["data"]["marketing_use_allowed"] is False

    resp = client.get(f"/v1/projects/{api_project}/profile", headers=auth)
    assert resp.json()["data"]["total"] == 1

    # 未认证必须 401
    assert client.get(f"/v1/profile/items/{item_id}").status_code == 401


# ---------- 16 API 门禁 ----------

def test_profile_api_guards(client, auth, api_project):
    # 创建直接开启营销授权 → 400
    resp = client.post(f"/v1/projects/{api_project}/profile/items", json={
        "kind": "explicit_preference", "statement": "x", "marketing_use_allowed": True,
    }, headers=auth)
    assert resp.status_code == 400
    # 未知层 → 400
    resp = client.post(f"/v1/projects/{api_project}/profile/items", json={
        "kind": "secret_layer", "statement": "x",
    }, headers=auth)
    assert resp.status_code == 400
    # 推测项授权营销 → 400
    resp = client.post(f"/v1/projects/{api_project}/profile/items", json={
        "kind": "ai_inference", "statement": "推测",
    }, headers=auth)
    item_id = resp.json()["data"]["item_id"]
    resp = client.post(f"/v1/profile/items/{item_id}/marketing-authorization",
                       json={"allowed": True}, headers=auth)
    assert resp.status_code == 400
    # PATCH 直接置真 → 400
    resp = client.patch(f"/v1/profile/items/{item_id}",
                        json={"marketing_use_allowed": True}, headers=auth)
    assert resp.status_code == 400
    # 授权端点缺 allowed → 400
    resp = client.post(f"/v1/profile/items/{item_id}/marketing-authorization",
                       json={}, headers=auth)
    assert resp.status_code == 400
    # 不存在项 → 404
    resp = client.get("/v1/profile/items/UP-不存在", headers=auth)
    assert resp.status_code == 404


# ---------- 17 提取端点与消息管线 ----------

def test_profile_extract_api_and_message_hook(client, auth, api_project):
    resp = client.post(
        f"/v1/projects/{api_project}/conversations", json={"title": "t"}, headers=auth
    )
    conversation_id = resp.json()["data"]["conversation_id"]

    resp = client.post(f"/v1/conversations/{conversation_id}/profile/extract",
                       json={"text": "我通常早睡。我喜欢安静的场合。"}, headers=auth)
    assert resp.status_code == 200, resp.text
    created = resp.json()["data"]["created"]
    assert len(created) == 2
    assert {str(i["kind"]) for i in created} == {"stable_tendency", "explicit_preference"}

    # 消息端点自动挂接：回复带画像候选，且不重复建项
    resp = client.post(f"/v1/conversations/{conversation_id}/messages",
                       json={"content": "我现在在准备答辩"}, headers=auth)
    assert resp.json()["data"]["profile_changes"] == ["profile:+1"]
    resp = client.post(f"/v1/conversations/{conversation_id}/messages",
                       json={"content": "我现在在准备答辩"}, headers=auth)
    assert resp.json()["data"]["profile_changes"] == []

    resp = client.get(f"/v1/projects/{api_project}/profile/items", headers=auth)
    assert len(resp.json()["data"]["items"]) == 3


# ---------- 18 导出/备份/恢复（item_id 业务主键链） ----------

def test_profile_backup_restore_roundtrip(tmp_path):
    from senta.io.data import DataManager

    config = {
        "storage": {
            "backend": "sqlite",
            "db_url": f"sqlite:///{tmp_path / 'profile.db'}",
            "object_dir": str(tmp_path / "objects"),
        }
    }
    kernel = SdaKernel(config=config)
    service = ProfileService(kernel)
    project = kernel.create_project("画像备份项目")
    service.add_item(project_id=project.project_id, user_id=default_user_id(project.project_id),
                     kind="explicit_preference", statement="我喜欢安静的场合", source="api:user")
    service.add_item(project_id=project.project_id, user_id=default_user_id(project.project_id),
                     kind="ai_inference", statement="推测项", source="conversation:M-1")
    before = [(i.item_id, str(i.kind), i.statement)
              for i in service.list_items(project.project_id, include_deleted=True)]

    dm = DataManager(kernel)
    backup = dm.backup(project.project_id, label="v1")
    kernel.delete_project(project.project_id)
    assert service.list_items(project.project_id, include_deleted=True) == []
    dm.restore(backup["backup_id"])
    after = [(i.item_id, str(i.kind), i.statement)
             for i in service.list_items(project.project_id, include_deleted=True)]
    assert before == after
    # 恢复后按业务主键可取（item_id 在恢复链中优先于 decision_id）
    assert service.get_item(before[0][0]).statement == "我喜欢安静的场合"
