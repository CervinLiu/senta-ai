"""第二轮第二批反例回归（2026-11-08 修正单第 5–9 项）。

每条用例都是修正单里点名的一条"旧行为不成立"的反例，写成正确的行为断言：
长会话取最新、长材料尾部可达、截断如实告知、原件撤回连带派生事实、画像只在
确认且开启时进入背景、导出带真实正文、导入重挂关联并原子编号、删除后仍可恢复
本人原件、低置信度与 UI 覆盖如实标注。

运行：``python3 -m pytest tests/test_fix_round2_batch2.py -q``
"""

from __future__ import annotations

import threading

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.context import ContextManager
from senta.context.withdrawal import withdraw_evidence
from senta.conversation import ProfileService
from senta.conversation.pipeline import ConversationPipeline
from senta.conversation.schemas import ExtractionItem, ExtractionResult
from senta.core.config import load_config
from senta.domain.deliberation import ConsensusResult, Deliberation, DissentReport
from senta.evidence.document import extract_text
from senta.framework.extensions import deletion_notice
from senta.io import DataManager, DecisionContextFile
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


def make_kernel() -> SdaKernel:
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"},
                "decision": {"hard_constraint_action": "eliminate"},
                "api": {}, "logging": {}, "governance": {}},
        storage=MemoryStorageAdapter(),
    )


@pytest.fixture()
def client() -> TestClient:
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "test-key"
    return TestClient(create_app(config))


@pytest.fixture()
def auth() -> dict:
    return {"X-API-Key": "test-key"}


# ---------- 5. 长背景 / 长材料 / 撤回依赖 ----------


def test_chat_context_reads_the_truly_latest_message():
    """205 条消息时，第 206 条的新硬限制必须进入背景，而不是永远取最早的 200 条。"""
    kernel = make_kernel()
    project = kernel.create_project("长会话项目")
    conversation = kernel.create_conversation(project.project_id, "长会话")
    for index in range(1, 206):
        kernel.add_message(conversation.conversation_id, "user", f"历史消息第 {index} 条，内容为背景闲聊")
    kernel.add_message(conversation.conversation_id, "user", "补充一条硬限制：总预算不得超过 300 元")

    assembled = ContextManager(kernel).assemble(
        project.project_id, query="预算上限", conversation_id=conversation.conversation_id,
    )
    text = "\n".join(assembled.sections.values())
    assert "总预算不得超过 300 元" in text, "最新一条消息没进背景，仍被最早的 200 条挡住"
    assert "历史消息第 1 条" not in text, "背景里出现最早的消息，说明取的是升序前 200 条"


def test_long_material_tail_is_reachable_by_retrieval():
    """长材料只取开头会让尾句永远检索不到；分块后命中哪块引用哪块。"""
    kernel = make_kernel()
    project = kernel.create_project("长材料项目")
    filler = "这是一段与查询无关的背景说明，用于占满篇幅。" * 200
    body = filler + "\n尾句：供应商锁价窗口截止 12 月 31 日，之后每吨上涨 8%。"
    evidence = kernel.register_evidence(project.project_id, "text", body.encode("utf-8"),
                                        title="长材料", extracted_text=body)

    assembled = ContextManager(kernel).assemble(project.project_id, query="锁价窗口截止日期")
    text = "\n".join(assembled.sections.values())
    assert "锁价窗口截止 12 月 31 日" in text, "长材料尾句检索不到，说明只读了开头"
    hits = [s for s in assembled.manifest["sources"] if s["evidence_id"] == evidence.evidence_id]
    assert hits and hits[0]["chunk"].startswith(evidence.evidence_id), "命中未记账到具体分块"


def test_csv_truncation_is_declared_instead_of_claiming_complete():
    """CSV 只读前 500 行，就不能标 degraded=false 冒称读全。"""
    rows = ["方案,预算"] + [f"方案{i},{i * 100}" for i in range(1, 601)]
    raw = ("\n".join(rows) + "\n").encode("utf-8")
    output = extract_text(raw, "csv")
    assert output.meta["degraded"] is True
    assert output.meta["truncated"] is True
    assert output.meta["read_rows"] == 500
    assert output.meta["unread_scope"] and output.meta["degrade_reason"]

    kernel = make_kernel()
    project = kernel.create_project("截断项目")
    evidence = kernel.register_evidence(project.project_id, "csv", raw, title="大表",
                                        extracted_text=output.text, extraction_meta=output.meta)
    assembled = ContextManager(kernel).assemble(project.project_id, query="方案 599 的预算")
    notice = assembled.sections.get("资料覆盖说明", "")
    assert evidence.evidence_id in notice, "背景里没有覆盖说明，用户无法知道哪些内容没读"
    assert output.meta["unread_scope"] in notice, "未覆盖范围没写进背景"


def test_withdrawing_file_also_drops_facts_derived_from_it():
    """派生事实的 source_ids 必须同时含消息编号与原件编号，否则撤回原件找不到依赖。"""
    kernel = make_kernel()
    project = kernel.create_project("撤回依赖项目")
    evidence = kernel.register_evidence(project.project_id, "text", b"original",
                                        extracted_text="原件事实：预算必须 800 元")
    decision = kernel.create_decision(project.project_id, "撤回依赖验证")
    pipeline = ConversationPipeline(kernel)
    message = kernel.add_message(
        decision.conversation_id or kernel.create_conversation(project.project_id).conversation_id,
        "user", "我看过附件，预算必须 800 元", attachments=[evidence.internal_id],
    )
    changes = pipeline._merge_candidates(
        decision.decision_id,
        ExtractionResult(items=[ExtractionItem(kind="fact", statement="预算必须 800 元")]),
        source_prefix=f"message:{message.message_id}",
        source_text=message.content,
        evidence_ids=[evidence.evidence_id],
    )
    assert changes, "抽取没有落到上下文"
    merged = kernel.get_decision(decision.decision_id)
    fact = next(f for f in merged.facts if f.statement == "预算必须 800 元")
    assert f"message:{message.message_id}" in fact.source_ids, "事实没记住来自哪条消息"
    assert evidence.evidence_id in fact.source_ids, "事实没记住依据哪份原件，撤回时找不到依赖"

    kernel.set_decision_status(decision.decision_id, "confirmed")
    before = "\n".join(ContextManager(kernel).assemble(project.project_id, query="预算").sections.values())
    assert "预算必须 800 元" in before

    withdraw_evidence(kernel, evidence.evidence_id, actor="user")
    after_assembled = ContextManager(kernel).assemble(project.project_id, query="预算")
    after = "\n".join(after_assembled.sections.values())
    assert "预算必须 800 元" not in after, "原件撤回后，派生事实仍在影响新判断"
    assert "资料撤回声明" in after_assembled.sections


# ---------- 6. 画像编辑与许可后的实际使用 ----------


def test_confirmed_profile_item_enters_chat_context_and_switch_off_removes_it():
    kernel = make_kernel()
    project = kernel.create_project("画像使用项目")
    service = ProfileService(kernel)
    service.add_item(project_id=project.project_id, user_id="U-test", kind="explicit_preference",
                     statement="长期偏好可预期的排期", confirmed=True, actor="user")
    service.add_item(project_id=project.project_id, user_id="U-test", kind="explicit_preference",
                     statement="未经确认的推测偏好", confirmed=False, actor="extractor")

    text = "\n".join(ContextManager(kernel).assemble(project.project_id, query="排期").sections.values())
    assert "长期偏好可预期的排期" in text, "已确认画像没有进入聊天背景"
    assert "未经确认的推测偏好" not in text, "未确认的推测被当成事实使用"

    project.metadata["profile_enabled"] = False
    kernel._save_project(project)
    off = "\n".join(ContextManager(kernel).assemble(project.project_id, query="排期").sections.values())
    assert "长期偏好可预期的排期" not in off, "关闭画像使用后仍进入背景"


def test_profile_patch_accepts_confirmed_field_from_client(client, auth):
    """页面把 confirmed 一起提交时，后端不能报 validation_error 又假装改好了。"""
    project_id = client.post("/v1/projects", json={"name": "画像编辑"}, headers=auth).json()["data"]["project_id"]
    created = client.post(f"/v1/projects/{project_id}/profile/items", json={
        "kind": "explicit_preference", "statement": "偏好固定周期", "confirmed": False,
    }, headers=auth)
    assert created.status_code == 200, created.text
    item_id = created.json()["data"]["item_id"]

    patched = client.patch(f"/v1/profile/items/{item_id}",
                           json={"statement": "偏好固定周期复盘", "confirmed": True}, headers=auth)
    assert patched.status_code == 200, patched.text
    assert patched.json()["data"]["confirmed"] is True
    readback = client.get(f"/v1/projects/{project_id}/profile/items", headers=auth).json()["data"]["items"]
    stored = next(i for i in readback if i["item_id"] == item_id)
    assert stored["confirmed"] is True and stored["statement"] == "偏好固定周期复盘"


# ---------- 7. 导出 / 导入携带正文与关联 ----------


def _decision_with_rich_archive(kernel: SdaKernel):
    project = kernel.create_project("档案导出项目")
    decision = kernel.create_decision(project.project_id, "档案导出验证")
    kernel.update_decision_context(decision.decision_id, {
        "options": [{"option_id": "O1", "name": "甲", "attributes": {"budget": 100}},
                    {"option_id": "O2", "name": "乙", "attributes": {"budget": 80}}],
        "preferences": [{"preference_id": "P1", "dimension": "cost", "weight": 1.0, "direction": "min"}],
    })
    kernel.set_decision_status(decision.decision_id, "confirmed")
    kernel.evaluate_decision(decision.decision_id)
    plan = kernel.create_plan(decision.decision_id, "甲计划", [{"title": "只读核对", "risk_level": "low"}])
    retrospect = kernel.create_retrospect(decision.decision_id, plan_id=plan.plan_id,
                                          actual_outcome="按期完成",
                                          lessons=["独特复盘句：下次先锁定供应商再定排期"])
    deliberation = Deliberation(deliberation_id="DL-EXPORT01", decision_id=decision.decision_id,
                                project_id=project.project_id, title="导出审议标题")
    kernel.docs.save("deliberation", deliberation.deliberation_id, project.project_id,
                     deliberation.to_dict())
    kernel.docs.save("consensus_result", "CON-EXPORT01", project.project_id, ConsensusResult(
        consensus_id="CON-EXPORT01", deliberation_id=deliberation.deliberation_id,
        decision_id=decision.decision_id, consensus_level=0.66,
        agreements=["独特共识句：成本优先被两个视角认同"],
        disagreements=["独特分歧句：进度权重仍有争议"],
        minority_opinions=[{"perspective_id": "PS1", "option_id": "O2",
                            "reasoning": "独特少数意见句：乙方案更稳"}],
    ).to_dict())
    kernel.docs.save("dissent_report", "DIS-EXPORT01", project.project_id, DissentReport(
        dissent_id="DIS-EXPORT01", deliberation_id=deliberation.deliberation_id,
        minority_opinions=[{"perspective_id": "PS1", "option_id": "O2",
                            "reasoning": "独特少数意见句：乙方案更稳"}],
    ).to_dict())
    return project, decision, retrospect


def test_export_carries_real_deliberation_and_retrospect_body():
    kernel = make_kernel()
    project, decision, retrospect = _decision_with_rich_archive(kernel)
    files = DecisionContextFile(kernel)
    payload = files.export_json(decision.decision_id)
    data = files.build(decision.decision_id)

    assert data["retrospects"] and data["retrospects"][0]["retrospect_id"] == retrospect.retrospect_id
    assert any(d.get("consensus") and d.get("dissent") for d in data["deliberations"]), \
        "导出里审议只剩壳，共识/分歧正文丢了"
    for sentence in ("独特复盘句", "独特共识句", "独特分歧句", "独特少数意见句"):
        assert sentence in payload, f"导出 JSON 找不到：{sentence}"

    markdown = files.export_markdown(decision.decision_id)
    assert "## 深入审议" in markdown and "## 复盘" in markdown
    for sentence in ("独特复盘句", "独特共识句", "独特分歧句"):
        assert sentence in markdown, f"导出 Markdown 找不到：{sentence}"


def test_import_restores_associations_and_points_to_new_objects():
    kernel = make_kernel()
    _project, decision, _retrospect = _decision_with_rich_archive(kernel)
    payload = DecisionContextFile(kernel).export_json(decision.decision_id)

    target = kernel.create_project("导入目标项目")
    result = DecisionContextFile(kernel).import_json(target.project_id, payload)
    assert result["status"] == "imported"
    assert result["decision_id"] != decision.decision_id
    assert result["imported"]["retrospects"] == 1
    assert result["imported"]["deliberations"] == 1
    assert result["imported"]["plans"] == 1

    imported = kernel.get_decision(result["decision_id"])
    assert imported.project_id == target.project_id
    assert imported.conversation_id is None, "跨项目导入仍沿用旧会话编号"
    assert imported.retrospect_ids, "复盘关联没重建"
    retrospects = kernel.list_retrospects(result["decision_id"])
    assert all(r.decision_id == result["decision_id"] for r in retrospects)
    assert all(r.project_id == target.project_id for r in retrospects)
    assert any("独特复盘句" in lesson for r in retrospects for lesson in r.lessons)

    plans = kernel.docs.list("execution_plan", project_id=target.project_id, limit=100)
    assert plans and all(p["decision_id"] == result["decision_id"] for p in plans)
    assert all(task["plan_id"] == p["plan_id"] for p in plans for task in p["tasks"]), \
        "计划任务仍指向旧 plan_id"

    deliberations = kernel.docs.list("deliberation", project_id=target.project_id, limit=100)
    assert deliberations and all(d["decision_id"] == result["decision_id"] for d in deliberations)
    new_ids = {d["deliberation_id"] for d in deliberations}
    consensuses = kernel.docs.list("consensus_result", project_id=target.project_id, limit=100)
    assert consensuses and {c["deliberation_id"] for c in consensuses} <= new_ids, \
        "共识没挂到新审议上"
    assert any("独特共识句" in a for c in consensuses for a in c["agreements"])


def test_concurrent_imports_never_share_a_business_id(monkeypatch):
    """编号分配是 count+避碰+save，必须原子；顺序 count+check 会撞号。"""
    original = DecisionContextFile._allocate_decision_id

    def slow_allocate(self, project_id: str) -> str:
        candidate = original(self, project_id)
        # 放大"算完编号 → 落库"之间的窗口，让并发真实重叠
        threading.Event().wait(0.05)
        return candidate

    monkeypatch.setattr(DecisionContextFile, "_allocate_decision_id", slow_allocate)

    kernel = make_kernel()
    source = kernel.create_project("编号来源")
    decision = kernel.create_decision(source.project_id, "并发编号验证")
    payload = DecisionContextFile(kernel).export_json(decision.decision_id)
    target = kernel.create_project("并发导入目标")

    barrier = threading.Barrier(2)
    results: list[dict] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            barrier.wait(timeout=5)
            results.append(DecisionContextFile(kernel).import_json(target.project_id, payload))
        except BaseException as exc:  # 线程内异常要带回主线程
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=20)

    assert not errors, errors
    assert len(results) == 2
    ids = {row["decision_id"] for row in results}
    assert len(ids) == 2, f"两次并发导入拿到同一业务编号：{ids}"
    stored = kernel.docs.list("decision_context", project_id=target.project_id, limit=100)
    assert len(stored) == 2, "并发导入互相覆盖，落库只剩一条"


# ---------- 8. 备份恢复与删除说明 ----------


def test_backup_copies_bytes_and_restores_after_project_delete():
    kernel = make_kernel()
    project = kernel.create_project("备份恢复项目")
    conversation = kernel.create_conversation(project.project_id, "备份会话")
    message = kernel.add_message(conversation.conversation_id, "user", "备份前的消息正文")
    raw = b"original-file-bytes-for-backup"
    evidence = kernel.register_evidence(project.project_id, "text", raw, title="原件",
                                        extracted_text="原件正文：合同价 120 万")

    backup = DataManager(kernel).backup(project.project_id, "删除前")
    assert backup["objects"] >= 1, "备份没有复制原件字节，只留了 object_keys"

    kernel.delete_project(project.project_id)
    # get_project 对已删项目统一抛 404（对外语义），这里看落库状态
    assert kernel.docs.get_by_business_id("project", project.project_id)["status"] == "deleted"

    restored = DataManager(kernel).restore(backup["backup_id"])
    assert restored["entities_restored"] > 0
    assert restored["objects_restored"] >= 1
    assert kernel.get_project(project.project_id).status == "active", "恢复后项目仍是已删除状态"

    back = kernel.get_evidence(evidence.evidence_id)
    assert back.extracted_text == "原件正文：合同价 120 万"
    assert kernel.storage.objects().get(back.raw_ref) == raw, "原件字节没写回，恢复是假的"

    stored_message = kernel.docs.get_by_business_id("message", message.message_id)
    assert stored_message["content"] == "备份前的消息正文", "消息键没按 message_id 落库，恢复后读不到"


def test_deletion_notice_states_what_is_actually_retained():
    notice = deletion_notice()
    assert notice["retained"]["backup"] is True and notice["retained"]["audit_event"] is True
    boundaries = notice["boundaries"]
    assert "原件副本" in boundaries["backup"]
    assert "不承诺为零正文" in boundaries["audit_event"], \
        "审计实际可能含问题陈述，却按零正文告知"


# ---------- 9. 失败状态、语言与质量提示 ----------


class _FakeOcrEngine:
    """注入式假引擎：不走二进制，只喂固定词行，用来验证置信度标注。"""

    psm = 3

    def __init__(self, rows: list[dict]) -> None:
        self._rows = rows

    def image_to_rows(self, raw: bytes, mime_type: str = "") -> list[dict]:
        return list(self._rows)

    def version(self) -> str:
        return "fake-1.0"

    def languages(self) -> str:
        return "eng"

    def available(self) -> bool:
        return True

    @staticmethod
    def _row(text: str, conf: int, line: int) -> dict:
        return {"text": text, "conf": conf, "left": 10, "top": 10 + line * 30,
                "width": 80, "height": 20, "block_num": 1, "par_num": 1, "line_num": line}


def _png_bytes() -> bytes:
    from PIL import Image

    buffer = __import__("io").BytesIO()
    Image.new("RGB", (120, 120), "white").save(buffer, format="PNG")
    return buffer.getvalue()


def test_low_confidence_ocr_region_is_marked_uncertain():
    pytest.importorskip("PIL")
    from senta.evidence.vision import TesseractVisionAdapter

    engine = _FakeOcrEngine([
        _FakeOcrEngine._row("模糊不清的一行", 35, 1),
        _FakeOcrEngine._row("清楚的一行", 96, 2),
    ])
    analysis = TesseractVisionAdapter(engine=engine).analyze_detailed(_png_bytes(), "image/png")
    lines = [r for r in analysis.regions if r.kind == "text_block"]
    assert len(lines) == 2
    fuzzy = next(r for r in lines if "模糊" in r.text)
    clear = next(r for r in lines if "清楚" in r.text)
    assert fuzzy.confidence < 0.6 and fuzzy.uncertain is True
    assert "置信度偏低" in fuzzy.uncertainty_reason
    assert clear.uncertain is False and clear.uncertainty_reason == "", \
        "高置信度区域被误标不确定，提示会变成噪音"


def _frontend_dir():
    """向上找 frontend/index.html：两种包布局（backend/、根目录）都成立。"""
    import os
    from pathlib import Path

    configured = os.getenv("SENTA_FRONTEND_DIR")
    if configured:
        return Path(configured)
    here = Path(__file__).resolve()
    for parent in here.parents[:4]:
        candidate = parent / "frontend"
        if (candidate / "index.html").exists():
            return candidate
    return here.parents[2] / "frontend"


def test_client_capabilities_spell_out_ui_coverage():
    """能力清单要逐项说清"已接页面 / 仅接口 / 未启用"，不能把接口存在当页面可用。"""
    from senta.api.hosted import create_hosted_app

    config = load_config("test", apply_env=False)
    config["profile"] = "production"
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = "offline-hosted-capability-key"
    config["auth"]["token_secret"] = "offline-hosted-capability-signing-secret"
    config["models"].update(enabled=False, fallback_order=[], cache_enabled=False)
    config["client"] = {"monthly_allowance_cny": 100, "daily_tasks": 12}
    config["isolation"]["voice"] = {"local_enabled": False, "cloud_enabled": False}
    frontend = _frontend_dir()
    if not (frontend / "index.html").exists():
        pytest.skip("hosted frontend not present in framework-only layout")

    app = create_hosted_app(config=config, frontend_dir=frontend)
    with TestClient(app) as hosted:
        token = hosted.post("/api/client/bootstrap", json={}).json()["data"]["access_token"]
        resp = hosted.get("/api/client/capabilities", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 200, resp.text
    coverage = resp.json()["data"]["ui_coverage"]
    for state in ("wired", "api_only", "disabled"):
        assert state in coverage["note"], f"说明里没定义 {state}"
    items = coverage["items"]
    assert items, "没有逐项说明页面/接口/未启用"
    assert set(items.values()) <= {"wired", "api_only", "disabled"}, \
        f"出现了未定义的状态：{set(items.values())}"
    assert items["decision_switch"] == "wired"
    assert items["voice_input"] == "disabled"
