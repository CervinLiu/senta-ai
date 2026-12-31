"""多维模型路由测试（SDA-MOD-008）：硬过滤/软评分/决策留痕/网关集成/费用记账。

覆盖清单：
 1 费用优先：同 priority 选便宜
 2 延迟优先：同费用选快
 3 priority 压过费用
 4 token 上限硬过滤（大请求出局）
 5 隐私 local_only 硬过滤
 6 预算不足硬过滤（估算费用 > 剩余）
 7 能力不支持硬过滤
 8 实测延迟观测改变路由结果
 9 决策记录 rejected 原因与 scores
10 无合格候选 → 显式降级静态路由（degraded 标记）
11 确定性：同输入同决策
12 网关集成：路由决策进 on_call 记录
13 网关集成：成功后回填实测延迟
14 网关集成：月度费用预算耗尽报错
15 工厂：routing 配置构建路由器 + 未列出适配器自动补候选
16 工厂：无 routing 配置 → 传统路由（兼容）
17 网关集成：显式指定适配器（审议）不走多维路由
"""

from __future__ import annotations

import pytest

from senta.core.errors import BudgetExceededError
from senta.models.factory import build_gateway
from senta.models.gateway import ModelGateway
from senta.models.mock import MockAdapter
from senta.models.router import ModelRouter, RoutingCandidate


def _router(**candidates) -> ModelRouter:
    router = ModelRouter()
    for name, spec in candidates.items():
        router.add_candidate(RoutingCandidate(name=name, **spec))
    return router


def _chat(gateway, content: str = "你好"):
    return gateway.chat(capability="fast_chat",
                        messages=[{"role": "user", "content": content}])


# ---------- 单元：硬过滤与软评分 ----------

def test_cost_priority_when_priority_equal():
    router = _router(
        cheap={"priority": 5, "cost_per_1k_tokens_cny": 0.001, "latency_hint_ms": 900},
        pricey={"priority": 5, "cost_per_1k_tokens_cny": 0.01, "latency_hint_ms": 900},
    )
    decision = router.decide("fast_chat", estimated_tokens=1000)
    assert decision.chosen == "cheap"
    assert decision.estimated_cost_cny == pytest.approx(0.001)


def test_latency_priority_when_cost_equal():
    router = _router(
        slow={"priority": 5, "latency_hint_ms": 3000},
        quick={"priority": 5, "latency_hint_ms": 300},
    )
    decision = router.decide("fast_chat")
    assert decision.chosen == "quick"
    assert decision.estimated_latency_ms == 300


def test_priority_beats_cost():
    router = _router(
        cheap={"priority": 1, "cost_per_1k_tokens_cny": 0.0, "latency_hint_ms": 100},
        premium={"priority": 9, "cost_per_1k_tokens_cny": 0.05, "latency_hint_ms": 5000},
    )
    decision = router.decide("deep_reasoning", estimated_tokens=1000)
    assert decision.chosen == "premium"  # priority 9*100 压过费用与延迟扣分


def test_token_limit_hard_filter():
    router = _router(
        small={"priority": 9, "token_limit": 4000, "latency_hint_ms": 100},
        big={"priority": 1, "token_limit": 0, "latency_hint_ms": 2000},
    )
    decision = router.decide("long_context", estimated_tokens=8000)
    assert decision.chosen == "big"
    assert any(r["name"] == "small" and "上限" in r["reason"] for r in decision.rejected)


def test_privacy_local_only_filter():
    router = _router(
        cloud={"priority": 9, "privacy": "cloud"},
        local={"priority": 1, "privacy": "local"},
    )
    decision = router.decide("fast_chat", require_privacy="local")
    assert decision.chosen == "local"
    assert any(r["name"] == "cloud" and "隐私" in r["reason"] for r in decision.rejected)


def test_router_privacy_policy_local_only():
    router = ModelRouter(privacy_policy="local_only")
    router.add_candidate(RoutingCandidate(name="cloud", priority=9))
    router.add_candidate(RoutingCandidate(name="local", priority=1, privacy="local"))
    decision = router.decide("fast_chat")
    assert decision.chosen == "local"


def test_budget_filter():
    router = _router(
        pricey={"priority": 5, "cost_per_1k_tokens_cny": 0.01},
        cheap={"priority": 5, "cost_per_1k_tokens_cny": 0.0001},
    )
    decision = router.decide("fast_chat", estimated_tokens=1000, budget_remaining_cny=0.005)
    assert decision.chosen == "cheap"
    assert any(r["name"] == "pricey" and "预算" in r["reason"] for r in decision.rejected)


def test_capability_filter():
    router = _router(
        chatty={"priority": 9, "supports": {"fast_chat"}},
        visiony={"priority": 1, "supports": {"vision"}},
    )
    decision = router.decide("vision")
    assert decision.chosen == "visiony"
    assert any(r["name"] == "chatty" and "不支持" in r["reason"] for r in decision.rejected)


def test_observed_latency_changes_routing():
    router = _router(
        a={"priority": 5, "latency_hint_ms": 100},
        b={"priority": 5, "latency_hint_ms": 100},
    )
    assert router.decide("fast_chat").chosen == "a"  # 同名按字典序，确定
    router.observe("a", 5000)  # 实测变慢
    router.observe("a", 5000)
    assert router.estimated_latency("a") == 5000
    assert router.decide("fast_chat").chosen == "b"  # 实测延迟改变选择


def test_decision_records_reasons_and_scores():
    router = _router(
        good={"priority": 7, "latency_hint_ms": 200},
        bad={"priority": 1, "latency_hint_ms": 9000},
    )
    decision = router.decide("fast_chat")
    assert decision.chosen == "good"
    assert decision.reasons and "good" in decision.reasons[0]
    assert set(decision.scores) == {"good", "bad"}
    assert decision.scores["good"] > decision.scores["bad"]
    assert decision.to_dict()["capability"] == "fast_chat"


def test_no_eligible_candidate_marks_degraded():
    router = _router(only_cloud={"priority": 5, "privacy": "cloud"})
    decision = router.decide("fast_chat", require_privacy="local")
    assert decision.chosen == ""
    assert decision.degraded is True
    assert decision.chain == []


def test_decision_deterministic():
    router = _router(
        a={"priority": 5, "latency_hint_ms": 100},
        b={"priority": 5, "latency_hint_ms": 100},
    )
    first = router.decide("fast_chat", estimated_tokens=500)
    second = router.decide("fast_chat", estimated_tokens=500)
    assert first.to_dict() == second.to_dict()


# ---------- 集成：网关 + 工厂 ----------

def _counting_adapter(name: str) -> MockAdapter:
    return MockAdapter()


def test_gateway_records_routing_decision():
    calls: list[dict] = []
    gateway = build_gateway({"models": {"routing": {"candidates": [
        {"name": "mock", "priority": 5, "latency_hint_ms": 10},
    ]}}}, on_call=lambda record: calls.append(record))
    gateway.chat(capability="fast_chat", messages=[{"role": "user", "content": "你好"}])
    assert calls and "routing" in calls[-1]
    routing = calls[-1]["routing"]
    assert routing["chosen"] == "mock"
    assert routing["chain"][0] == "mock"  # 链首即选中；其余为有序 fallback
    assert routing["reasons"]


def test_gateway_observes_latency_after_success():
    gateway = build_gateway({"models": {"routing": {"candidates": [
        {"name": "mock", "priority": 5, "latency_hint_ms": 9999},
    ]}}})
    assert gateway.router.estimated_latency("mock") == 9999
    gateway.chat(capability="fast_chat", messages=[{"role": "user", "content": "你好"}])
    assert gateway.router.estimated_latency("mock") < 9999  # 实测延迟回填


def test_gateway_budget_routes_to_cheaper_candidate():
    # 月度预算极小：贵候选被预算硬过滤 → 路由到零费用候选，拒绝原因留痕
    calls: list[dict] = []
    gateway = build_gateway({"models": {
        "routing": {"candidates": [{"name": "mock", "priority": 5, "cost_per_1k_tokens_cny": 1.0}]},
        "monthly_budget_cny": 0.0001,
    }}, on_call=lambda record: calls.append(record))
    parsed, response = _chat(gateway)
    assert response.adapter == "persona_a"  # 自动补的零费用候选接住预算约束
    decision = gateway.last_routing_decisions[-1]
    assert any(r["name"] == "mock" and "预算" in r["reason"] for r in decision.rejected)


def test_gateway_monthly_budget_exceeded_all_candidates():
    # 唯一候选即超预算（无零费用候选可兜底）→ 投影校验显式报错，不静默调用
    router = ModelRouter()
    router.add_candidate(RoutingCandidate(name="mock", priority=5, cost_per_1k_tokens_cny=1.0))
    gateway = ModelGateway(adapters={"mock": MockAdapter()}, routes={}, router=router,
                           monthly_budget_cny=0.0001)
    with pytest.raises(BudgetExceededError):
        gateway.chat(capability="fast_chat", messages=[{"role": "user", "content": "你好"}])


def test_gateway_cost_recorded_in_call():
    calls: list[dict] = []
    gateway = build_gateway({"models": {"routing": {"candidates": [
        {"name": "mock", "priority": 5, "cost_per_1k_tokens_cny": 0.002},
    ]}}}, on_call=lambda record: calls.append(record))
    gateway.chat(capability="fast_chat", messages=[{"role": "user", "content": "你好"}])
    assert calls[-1]["cost_cny"] > 0  # 单价表生效，费用如实记录


def test_factory_router_auto_fills_unlisted_adapters():
    gateway = build_gateway({"models": {"routing": {"candidates": [
        {"name": "mock", "priority": 5},
    ]}}})
    assert gateway.router is not None
    assert "persona_a" in gateway.router.candidates  # 未列出也自动补候选
    assert "mock" in gateway.router.candidates


def test_factory_without_routing_uses_legacy_route():
    gateway = build_gateway({"models": {}})
    assert gateway.router is None
    parsed, response = _chat(gateway)
    assert response.adapter == "mock"  # 传统 routes 默认 mock，行为不变


def test_gateway_explicit_adapter_bypasses_router():
    calls: list[dict] = []
    gateway = build_gateway({"models": {"routing": {"candidates": [
        {"name": "mock", "priority": 5},
    ]}}}, on_call=lambda record: calls.append(record))
    # 显式指定适配器（审议语义）：不走多维路由、不改路由语义
    gateway.chat(capability="deep_reasoning", messages=[{"role": "user", "content": "x"}],
                 adapter="persona_a", allow_fallback=False)
    assert calls[-1]["adapter"] == "persona_a"
    assert "routing" not in calls[-1]


def test_gateway_router_fallback_when_no_eligible():
    # local_only 策略 + 全部 cloud 候选 → 无合格 → 显式降级静态路由（mock 仍在）
    gateway = build_gateway({"models": {"routing": {
        "privacy_policy": "local_only",
        "candidates": [{"name": "mock", "priority": 5, "privacy": "cloud"}],
    }}})
    parsed, response = _chat(gateway)
    assert response.adapter == "mock"
    decision = gateway.last_routing_decisions[-1]
    assert decision.degraded is True
    assert decision.fallback_used == "static_routes"
