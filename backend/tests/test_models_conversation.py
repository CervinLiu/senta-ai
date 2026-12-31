"""模型网关与会话管线测试：路由/fallback/缓存/预算/结构化校验/规则提取/确认门。"""

from __future__ import annotations

import pytest

from senta.conversation import ConversationPipeline, Extractor, rule_extract
from senta.conversation.extraction import items_to_context_objects
from senta.conversation.schemas import ExtractionItem, ExtractionResult
from senta.core.errors import BudgetExceededError
from senta.kernel import SdaKernel
from senta.models import MockAdapter, ModelGateway
from senta.models.base import ModelAdapter, ModelRequest, ModelResponse
from senta.storage.base import MemoryStorageAdapter


def make_kernel() -> SdaKernel:
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"},
                "decision": {"hard_constraint_action": "eliminate"},
                "api": {}, "logging": {}, "governance": {}},
        storage=MemoryStorageAdapter(),
    )


def make_gateway(**kwargs) -> ModelGateway:
    from senta.storage.base import InMemoryKV

    mock = MockAdapter(scripts=kwargs.pop("scripts", {}))
    kwargs.setdefault("cache", InMemoryKV())
    return ModelGateway(adapters={"mock": mock}, routes={"structured_extract": "mock"}, **kwargs)


# ---------- 网关 ----------

def test_gateway_mock_chat():
    gateway = make_gateway(scripts={"chat": {"你好": "你好，我是 Senta。"}})
    parsed, response = gateway.chat("fast_chat", [{"role": "user", "content": "你好"}])
    assert response.content == "你好，我是 Senta。"
    assert response.adapter == "mock"


def test_gateway_structured_output_validation():
    from senta.conversation.schemas import ExtractionResult

    gateway = make_gateway(scripts={"structured": {"预算": {"problem": "选方案", "items": []}}})
    parsed, response = gateway.chat(
        "structured_extract",
        [{"role": "user", "content": "预算一万元"}],
        json_schema=ExtractionResult.model_json_schema(),
        validator=ExtractionResult,
    )
    assert parsed is not None
    assert parsed["problem"] == "选方案"


def test_gateway_fallback_to_next_adapter():
    class BrokenAdapter(ModelAdapter):
        name = "broken"
        supports = {"fast_chat"}

        def chat(self, request):
            from senta.core.errors import ModelUnavailableError

            raise ModelUnavailableError("端点挂了")

    gateway = ModelGateway(
        adapters={"broken": BrokenAdapter(), "mock": MockAdapter(scripts={"chat": {"问题": "兜底回答"}})},
        routes={"fast_chat": "broken"},
        fallback_order=["mock"],
    )
    parsed, response = gateway.chat("fast_chat", [{"role": "user", "content": "问题"}])
    assert response.adapter == "mock"
    assert response.content == "兜底回答"


def test_gateway_degrade_to_rules():
    class BrokenAdapter(ModelAdapter):
        name = "broken"
        supports = {"fast_chat"}

        def chat(self, request):
            from senta.core.errors import ModelUnavailableError

            raise ModelUnavailableError("端点挂了")

    gateway = ModelGateway(adapters={"broken": BrokenAdapter()}, routes={"fast_chat": "broken"}, fallback_order=[])
    parsed, response = gateway.chat(
        "fast_chat", [{"role": "user", "content": "x"}],
        degrade_to=lambda: {"fallback": True},
    )
    assert parsed == {"fallback": True}
    assert response.degraded is True


def test_gateway_cache_hit():
    gateway = make_gateway(scripts={"chat": {"问题": "答案"}})
    gateway.chat("fast_chat", [{"role": "user", "content": "问题"}])
    _, response2 = gateway.chat("fast_chat", [{"role": "user", "content": "问题"}])
    assert response2.cache_hit is True


def test_gateway_budget_exceeded():
    gateway = make_gateway(daily_token_budget=10)
    with pytest.raises(BudgetExceededError):
        gateway.chat("fast_chat", [{"role": "user", "content": "很长的问题" * 50}])


def test_gateway_rejects_unknown_capability():
    from senta.core.errors import ValidationError

    gateway = make_gateway()
    with pytest.raises(ValidationError):
        gateway.chat("teleportation", [{"role": "user", "content": "x"}])


def test_gateway_records_calls():
    records = []
    gateway = make_gateway(scripts={"chat": {"问题": "答案"}}, on_call=records.append)
    gateway.chat("fast_chat", [{"role": "user", "content": "问题"}])
    assert records and records[0]["capability"] == "fast_chat"


def test_mock_embedding_deterministic():
    mock = MockAdapter()
    v1 = mock.embed(["测试文本"])
    v2 = mock.embed(["测试文本"])
    assert v1 == v2 and len(v1[0]) == 8


# ---------- 规则提取 ----------

def test_rule_extract_budget_constraint():
    result = rule_extract("我们预算不超过一万元，想办三场讲座")
    constraints = [i for i in result.items if i.kind == "constraint"]
    assert any("预算" in c.statement for c in constraints)
    budget = next(i for i in constraints if "预算" in i.statement)
    assert budget.detail["check"]["value"] == 10000


def test_rule_extract_unknown():
    result = rule_extract("我还没想好要不要请外援，不确定预算能不能覆盖")
    assert any(i.kind == "unknown" for i in result.items)


def test_rule_extract_emotional_note():
    result = rule_extract("我很纠结，不知道选哪个方案")
    assert result.emotional_note


def test_rule_extract_clarifications_when_sparse():
    result = rule_extract("在吗")
    assert result.clarifications  # 信息不足时主动澄清


# ---------- 管线 ----------

def test_pipeline_message_creates_candidates(kernel=None):
    kernel = make_kernel()
    project = kernel.create_project("聊天测试")
    conversation = kernel.create_conversation(project.project_id)
    pipeline = ConversationPipeline(kernel, Extractor())
    reply = pipeline.handle_message(conversation.conversation_id, "预算一万元以内，想办三场讲座，目标是最大化参与人数")
    assert reply.rational
    assert reply.clarifications  # 还缺候选方案
    messages = kernel.list_messages(conversation.conversation_id)
    assert any(str(m.role) == "assistant" for m in messages)


def test_pipeline_decision_merge_and_confirm():
    kernel = make_kernel()
    project = kernel.create_project("合并测试")
    conversation = kernel.create_conversation(project.project_id)
    pipeline = ConversationPipeline(kernel, Extractor())
    pipeline.handle_message(conversation.conversation_id, "预算一万元以内，想办讲座")
    decision_id = pipeline.ensure_decision(project.project_id, conversation.conversation_id, "办什么活动")
    reply2 = pipeline.handle_message(conversation.conversation_id, "候选有方案A讲座和方案B市集，我更喜欢互动性强的")
    decision = kernel.get_decision(decision_id)
    assert len(decision.options) >= 1
    assert len(decision.preferences) >= 1
    confirmed = pipeline.confirm_understanding(decision_id, approved=True)
    assert confirmed["status"] == "confirmed"
    assert str(kernel.get_decision(decision_id).status) == "confirmed"


def test_option_candidate_keeps_only_explicit_numeric_attributes():
    """模型候选只能保留用户原文可核验的值，不能补造 value 等属性。"""
    objects = items_to_context_objects(
        [ExtractionItem(
            kind="option", statement="方案 A",
            detail={"name": "方案 A", "attributes": {"budget": 5000, "value": 95}},
        )],
        "conversation:M-C-1-000001",
        "方案 A 的预算明确为 5000 元，效果尚未测量。",
    )
    option = objects["options"][0]
    assert option.attributes == {"budget": 5000}
    assert option.provenance["source_ids"] == ["conversation:M-C-1-000001"]
    assert option.provenance["candidate_status"] == "pending_confirmation"


def test_pipeline_preserves_distinct_facts_from_later_same_position_candidate():
    """候选 ID 基于来源+语义，不依赖提取索引；后续第一条事实不得覆盖先前事实。"""
    kernel = make_kernel()
    project = kernel.create_project("事实保留")
    conversation = kernel.create_conversation(project.project_id)
    decision_id = ConversationPipeline(kernel).ensure_decision(
        project.project_id, conversation.conversation_id, "选择方案"
    )
    pipeline = ConversationPipeline(kernel)
    first = ExtractionResult(items=[ExtractionItem(kind="fact", statement="场地报价为 5000 元")])
    second = ExtractionResult(items=[ExtractionItem(kind="fact", statement="志愿者确认有 8 人")])

    pipeline._merge_candidates(
        decision_id, first, source_prefix="conversation:M-C-1-000001", source_text="场地报价为 5000 元"
    )
    pipeline._merge_candidates(
        decision_id, second, source_prefix="conversation:M-C-1-000002", source_text="志愿者确认有 8 人"
    )
    facts = kernel.get_decision(decision_id).facts
    assert [fact.statement for fact in facts] == ["场地报价为 5000 元", "志愿者确认有 8 人"]
    assert [fact.source_ids for fact in facts] == [
        ["conversation:M-C-1-000001"], ["conversation:M-C-1-000002"],
    ]
