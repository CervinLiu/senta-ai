"""证据与上下文测试：文档提取、视觉版面、摄取确认、检索、组装预算、压缩可恢复、版本回滚。"""

from __future__ import annotations

import io
import json

import pytest

from senta.context import ContextManager, estimate_tokens
from senta.evidence import LocalVisionAdapter, detect_kind, extract_text
from senta.evidence.ingest import EvidenceIngestor
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


def make_kernel() -> SdaKernel:
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"},
                "decision": {"hard_constraint_action": "eliminate"},
                "api": {}, "logging": {}, "governance": {}},
        storage=MemoryStorageAdapter(),
    )


# ---------- 文档提取 ----------

def test_extract_plain_text_regions():
    output = extract_text("第一段内容。\n\n第二段内容。".encode("utf-8"), "text")
    assert "第一段" in output.text
    assert len(output.regions) == 2


def test_extract_csv_table():
    raw = "方案,预算\nA,4000\nB,8000\n".encode("utf-8")
    output = extract_text(raw, "csv")
    assert output.tables and output.tables[0][0] == ["方案", "预算"]
    assert len(output.tables[0]) == 3


def test_extract_json():
    output = extract_text(json.dumps({"a": 1}, ensure_ascii=False).encode("utf-8"), "json")
    assert '"a": 1' in output.text


def test_detect_kind():
    assert detect_kind("报告.pdf") == "pdf"
    assert detect_kind("数据.csv") == "csv"
    assert detect_kind("图.png") == "image"
    assert detect_kind("notes.md") == "markdown"


def test_pdf_extraction_if_available():
    try:
        from pypdf import PdfWriter
    except ImportError:
        pytest.skip("pypdf 未安装")
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buffer = io.BytesIO()
    writer.write(buffer)
    output = extract_text(buffer.getvalue(), "pdf")
    assert output.meta["pages"] == 1


def test_docx_extraction_if_available():
    try:
        import docx
    except ImportError:
        pytest.skip("python-docx 未安装")
    document = docx.Document()
    document.add_paragraph("测试段落")
    buffer = io.BytesIO()
    document.save(buffer)
    output = extract_text(buffer.getvalue(), "word")
    assert "测试段落" in output.text


# ---------- 视觉 ----------

def test_local_vision_adapter_on_png():
    # 构造一个简单 PNG（白底黑条）
    import struct
    import zlib

    width, height = 100, 100
    rows = b""
    for y in range(height):
        row = bytearray([0])  # filter none
        for x in range(width):
            if 20 <= y < 30:
                row.extend([0, 0, 0])
            else:
                row.extend([255, 255, 255])
        rows += bytes(row)
    def chunk(ctype, data):
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(rows))
    png += chunk(b"IEND", b"")

    adapter = LocalVisionAdapter()
    regions = adapter.analyze(png, "image/png")
    assert any(r.kind == "image" for r in regions)
    assert any(r.kind == "text_block" for r in regions)  # 黑条被识别为内容带


# ---------- 摄取 ----------

def test_ingest_text_creates_evidence_and_fact_candidates():
    kernel = make_kernel()
    project = kernel.create_project("摄取项目")
    ingestor = EvidenceIngestor(kernel)
    result = ingestor.ingest(project.project_id, "场地费报价为每场800元，共三场。".encode("utf-8"), "报价.txt")
    assert result["evidence_id"].startswith("E-")
    assert result["fact_candidates"]
    assert result["status"] == "pending_confirmation"
    evidence = kernel.get_evidence(result["evidence_id"])
    assert evidence.raw_ref
    # 原文在对象存储
    assert kernel.storage.objects().get(evidence.raw_ref)


def test_ingest_confirm_facts_enters_decision():
    kernel = make_kernel()
    project = kernel.create_project("确认项目")
    ingestor = EvidenceIngestor(kernel)
    result = ingestor.ingest(project.project_id, "预算上限一万元，含场地与物料。".encode("utf-8"), "brief.txt")
    decision = kernel.create_decision(project.project_id, "办活动")
    added = ingestor.confirm_facts(decision.decision_id, result["fact_candidates"])
    assert added >= 1
    assert len(kernel.get_decision(decision.decision_id).facts) == added


# ---------- 上下文 ----------

def test_token_estimation():
    assert estimate_tokens("你好世界") == 4
    assert estimate_tokens("hello world") >= 2


def test_context_assembly_within_budget():
    kernel = make_kernel()
    project = kernel.create_project("组装项目")
    conversation = kernel.create_conversation(project.project_id)
    for i in range(20):
        kernel.add_message(conversation.conversation_id, "user", f"第{i}条消息：" + "内容" * 50)
    manager = ContextManager(kernel, token_budget=500)
    assembled = manager.assemble(project.project_id, query="预算", conversation_id=conversation.conversation_id,
                                 token_budget=500)
    assert assembled.total_tokens <= 500
    assert assembled.manifest["sections"]
    assert assembled.manifest["manifest_hash"]


def test_context_uses_only_confirmed_facts_as_project_facts_and_checks_project():
    """候选事实不可提升为项目事实，且决策 ID 不得跨项目装配。"""
    from senta.core.errors import ValidationError
    from senta.domain.context import Fact

    kernel = make_kernel()
    project = kernel.create_project("事实项目")
    confirmed = kernel.create_decision(project.project_id, "已确认决策")
    draft = kernel.create_decision(project.project_id, "候选决策")
    kernel.update_decision_context(
        confirmed.decision_id,
        {"facts": [Fact(fact_id="F-confirmed", statement="已确认场地报价", source_ids=["E-confirmed"])]},
    )
    kernel.set_decision_status(confirmed.decision_id, "confirmed")
    kernel.update_decision_context(
        draft.decision_id,
        {"facts": [Fact(fact_id="F-draft", statement="候选天气预报", source_ids=["E-draft"])]},
    )
    manager = ContextManager(kernel)
    assembled = manager.assemble(project.project_id, token_budget=500)
    assert "已确认场地报价" in assembled.sections["项目事实"]
    assert "候选天气预报" not in assembled.sections["项目事实"]
    assert "候选天气预报" in assembled.sections["待确认事实候选（不可作为已确认事实）"]

    other = kernel.create_project("其他项目")
    with pytest.raises(ValidationError, match="不属于当前项目"):
        manager.assemble(other.project_id, decision_id=confirmed.decision_id)


def test_retrieval_ranks_relevant():
    kernel = make_kernel()
    manager = ContextManager(kernel)
    docs = [("d1", "预算控制方案"), ("d2", "户外拓展安全须知"), ("d3", "预算审批流程")]
    hits = manager.retrieve("预算", docs, top_k=2)
    assert "d1" in hits or "d3" in hits


def test_compress_keeps_originals_and_expands():
    kernel = make_kernel()
    project = kernel.create_project("压缩项目")
    conversation = kernel.create_conversation(project.project_id)
    kernel.add_message(conversation.conversation_id, "user", "预算不超过一万元，想办三场讲座")
    kernel.add_message(conversation.conversation_id, "assistant", "好的，了解了")
    manager = ContextManager(kernel)
    result = manager.compress_conversation(conversation.conversation_id, "第一轮")
    assert result["folded"] == 2
    assert "预算" in result["summary"]
    # 原文仍在
    messages = manager.expand_conversation(conversation.conversation_id)
    assert any("预算不超过一万元" in m.content for m in messages)
    # 人工修正
    corrected = manager.correct_summary(conversation.conversation_id, "修正后的摘要")
    assert corrected["corrected"]


def test_decision_version_rollback():
    kernel = make_kernel()
    project = kernel.create_project("回滚项目")
    decision = kernel.create_decision(project.project_id, "原始问题")
    kernel.update_decision_context(decision.decision_id, {"problem": "修改后的问题"})
    assert kernel.get_decision(decision.decision_id).problem == "修改后的问题"
    rolled = kernel.rollback_decision(decision.decision_id, 1)
    assert rolled.problem == "原始问题"
    assert rolled.version == 3  # 回滚也生成新版本
    assert kernel.list_decision_versions(decision.decision_id) == [1, 2, 3]
