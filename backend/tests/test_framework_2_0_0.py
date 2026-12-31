"""2.0.0 框架能力层回归：功能核对表、模型角色/四级路由、补齐/预留接口、密钥通电。

不调用真实模型、不联网、不采购、不发起外部动作。所有断言只针对「接口存在、
行为正确、状态诚实」。
"""
from __future__ import annotations

import pytest

from senta.framework import (
    FEATURE_MATRIX, coverage_summary, features_by_status, feature,
    STATUS_IMPLEMENTED, STATUS_PARTIAL, STATUS_RESERVED, STATUS_EXTERNAL, STATUS_MISSING,
)
from senta.framework import extensions as ext
from senta.models import roles


# ───────────────── 功能核对登记册 ─────────────────

def test_coverage_matrix_is_complete_and_consistent():
    s = coverage_summary()
    ids = {r.fid for r in FEATURE_MATRIX}
    assert len(ids) == len(FEATURE_MATRIX), "编号重复"
    # 文档一：F01–F35 + N01–N12 = 47 个标题
    assert s["total_titles"] == 47, s["titles"]
    assert "F01" in s["titles"] and "F35" in s["titles"]
    assert "N01" in s["titles"] and "N12" in s["titles"]
    # 每个标题至少一个小条目被核对
    for title in s["titles"]:
        assert any(r.fid.startswith(title + ".") for r in FEATURE_MATRIX), title
    # 逐状态计数之和 = 总数，且五类状态都有出现（诚实标注，不统一打勾）
    assert sum(s["by_status"].values()) == s["total_items"]
    assert s["by_status"][STATUS_IMPLEMENTED] > 0
    assert s["by_status"][STATUS_PARTIAL] > 0
    assert s["by_status"][STATUS_RESERVED] > 0
    assert s["by_status"][STATUS_EXTERNAL] > 0


def test_coverage_does_not_claim_everything_done():
    # 文档一硬要求：不能把接口/Mock 当完成、不能统一打勾
    assert feature("F07.3").status == STATUS_RESERVED  # 链接抓取只是接口
    assert feature("N02.5").status == STATUS_EXTERNAL  # 流式 ASR 未启用
    assert feature("N12.3").status == STATUS_EXTERNAL  # 真实调用链地区限制未接
    assert feature("F01.3").status == STATUS_IMPLEMENTED
    assert "接口存在不等于功能完成" in coverage_summary()["honest_note"]


# ───────────────── 模型角色 / 四级路由 ─────────────────

def test_model_roles_cover_document_two_roleset():
    names = {r.value for r in roles.ModelRole}
    # 文档二「最终拍板」点名的角色都在
    for required in ("reasoning", "dialogue", "router", "task_analyzer",
                     "vision", "document_vision", "table_extraction",
                     "verification", "safety", "compression", "critic",
                     "persona", "embedding", "reranker", "streaming_asr", "tts"):
        assert required in names, required
    spec = roles.role_spec(roles.ModelRole.STREAMING_ASR)
    assert "doubao" in " ".join(spec.suggested_providers)
    # Router 与 TaskAnalyzer 必须分别命名（文档二第4条）
    assert roles.ModelRole.ROUTER is not roles.ModelRole.TASK_ANALYZER


def test_four_level_routing_not_all_requests_use_many_models():
    plan_l0 = roles.tier_plan(roles.TaskTier.L0_RULE)
    assert plan_l0.model_count == 0
    plan_l1 = roles.tier_plan(roles.TaskTier.L1_FAST)
    assert plan_l1.model_count == 1
    plan_l3 = roles.tier_plan(roles.TaskTier.L3_DELIBERATION)
    assert plan_l3.model_count >= 3 and plan_l3.requires_confirmation
    # 分级：简单任务不升级、高风险强制升级、未知从严
    assert roles.classify_tier(is_trivial=True, is_pure_rule=True) == roles.TaskTier.L0_RULE
    assert roles.classify_tier(is_high_risk=True) == roles.TaskTier.L3_DELIBERATION
    assert roles.classify_tier(needs_multi_perspective=True) == roles.TaskTier.L3_DELIBERATION
    assert roles.classify_tier(needs_comparison=True) == roles.TaskTier.L2_MAIN_REVIEW


def test_tasklevel_to_tier_mapping_is_conservative():
    from senta.isolation.classify import TaskLevel
    assert roles.tier_from_task_level(TaskLevel.L0_OFFLINE_LOCAL) == roles.TaskTier.L0_RULE
    assert roles.tier_from_task_level(TaskLevel.L5_HIGH_RISK) == roles.TaskTier.L3_DELIBERATION
    assert roles.tier_from_task_level("totally_unknown") == roles.TaskTier.L3_DELIBERATION


def test_role_registry_names_missing_roles_not_silent():
    reg = roles.ModelRoleRegistry()
    # 未绑定一律 planned，missing 逐一列名（F18.3）
    assert all(reg.status(r) is roles.RoleStatus.PLANNED for r in roles.ModelRole)
    assert reg.missing([roles.ModelRole.REASONING, roles.ModelRole.CRITIC]) == ["reasoning", "critic"]
    reg.bind(roles.ModelRole.REASONING, "deepseek", provider="deepseek")
    assert reg.status(roles.ModelRole.REASONING) is roles.RoleStatus.BOUND
    assert reg.missing([roles.ModelRole.REASONING, roles.ModelRole.CRITIC]) == ["critic"]
    snap = reg.snapshot()
    assert "roles" in snap and "tiers" in snap and "bindings" in snap
    reg.unbind(roles.ModelRole.REASONING)
    assert reg.get(roles.ModelRole.REASONING) is None


# ───────────────── 补齐 / 预留接口行为 ─────────────────

def test_tone_style_never_changes_facts():
    for style in ext.ToneStyle:
        out = ext.tone_instruction(style)
        assert out["implementation"] == "interface"
        assert "facts" in out["must_not_change"] and "risks" in out["must_not_change"]
        assert "迎合" in out["guardrail"]


def test_classify_intent_five_ways():
    assert ext.classify_intent("帮我执行提交")["intent"] == "execute"
    assert ext.classify_intent("这是资料附件")["intent"] == "add_material"
    assert ext.classify_intent("我该选哪个，很纠结")["intent"] == "complex_choice"
    assert ext.classify_intent("这是什么？")["intent"] == "simple_question"
    assert ext.classify_intent("嗯……")["intent"] == "chat"


def test_link_ingest_default_disabled_and_honest():
    li = ext.LinkIngest()
    r = li.ingest("https://example.com/a")
    assert r.ok is False and "未启用" in r.degrade_reason
    ftp = li.ingest("ftp://x")
    assert ftp.ok is False and "http/https" in ftp.degrade_reason
    bad = li.ingest("javascript:alert(1)")
    assert bad.ok is False and "http/https" in bad.degrade_reason
    # 注入 fetcher 后可用；空内容如实标注，不猜
    li2 = ext.LinkIngest(fetcher=lambda u: "真实内容", enabled=True)
    assert li2.ingest("https://example.com").content == "真实内容"
    li3 = ext.LinkIngest(fetcher=lambda u: "", enabled=True)
    assert "不完整" in li3.ingest("https://example.com").degrade_reason


def test_custom_label_avoids_collision_without_changing_ownership():
    reg = ext.CustomLabelRegistry()
    a = reg.reserve_custom_label("D1", "internal-1", "跳槽决策")
    b = reg.reserve_custom_label("D2", "internal-2", "跳槽决策")
    assert a.label != b.label and a.internal_id == "internal-1" and b.internal_id == "internal-2"
    assert a.decision_id == "D1" and b.decision_id == "D2"


def test_support_never_claims_probability():
    out = ext.describe_support(0.62, data_basis="3 份材料 + 2 条硬约束",
                               assumptions=["收入稳定"], could_flip_if=["若 offer 撤回"])
    assert out["is_probability"] is False and out["value"] == 0.62
    assert out["unknowns_that_could_flip"] == ["若 offer 撤回"]


def test_extra_third_options_and_rollout_are_marked_as_interface():
    for s in ("scale_down", "defer", "do_nothing"):
        out = ext.build_extra_third_option(s)
        assert out["implementation"] == "interface" and out["fails_when"]
    with pytest.raises(ValueError):
        ext.build_extra_third_option("unknown")
    stages = ext.rollout_stages("方案A")
    assert stages["not_a_forecast"] is True and len(stages["stages"]) == 4
    assert {"正常", "乐观", "困难"} == {s["name"] for s in ext.standard_scenarios()}


def test_chain_status_tracks_pending_and_next():
    out = ext.chain_status({"understand", "ingest_material"})
    assert out["next"] == "build_context" and "compare" in out["pending"]


def test_provenance_signer_survives_restart_and_detects_tamper():
    kv = {}
    store = type("KV", (), {"get": lambda self, k: kv.get(k),
                            "set": lambda self, k, v: kv.__setitem__(k, v)})()
    s1 = ext.ProvenanceSigner(store)
    env = s1.sign("决策报告正文")
    assert s1.verify("决策报告正文", env)["verified"] is True
    assert s1.verify("决策报告正文(被改)", env)["verified"] is False
    # 重启后新实例用同一持久种子，旧证明仍可核验（N09.4）
    s2 = ext.ProvenanceSigner(store)
    assert s2.key_id == s1.key_id
    assert s2.verify("决策报告正文", env)["verified"] is True


def test_select_connector_prefers_idempotent_compensable():
    manifests = [
        {"connector_id": "risky", "capabilities": ["notify"], "permission_scopes": ["notify:internal"],
         "idempotent": False, "compensation": {"action": "none"}},
        {"connector_id": "safe", "capabilities": ["notify"], "permission_scopes": ["notify:internal"],
         "idempotent": True, "compensation": {"action": "compensate"}},
    ]
    out = ext.select_connector(manifests, "notify")
    assert out["selected"] == "safe" and out["compensable"] is True
    assert ext.select_connector(manifests, "notify", required_scopes={"admin"})["selected"] is None


def test_budget_policy_and_delivery_semantics_are_honest():
    assert ext.budget_policy(used_cny=50, limit_cny=100)["action"] == "proceed"
    assert ext.budget_policy(used_cny=85, limit_cny=100)["action"] == "degrade_with_notice"
    assert ext.budget_policy(used_cny=110, limit_cny=100)["action"] == "wait_for_confirmation"
    assert "不等于用户已收到" in ext.DELIVERY_SEMANTICS["notifier_called"]
    assert ext.deletion_notice()["retained"]["backup"] is True


def test_fact_lock_detects_cross_language_drift():
    a = ext.FactLock(numbers=(10000,), constraints=("budget<=10000",))
    b = ext.FactLock(numbers=(10000,), constraints=("budget<=10000",))
    c = ext.FactLock(numbers=(20000,), constraints=("budget<=10000",))
    assert ext.assert_cross_language_consistency({"zh-CN": a, "en": b})["consistent"] is True
    assert ext.assert_cross_language_consistency({"zh-CN": a, "ja": c})["consistent"] is False


def test_extension_registry_describes_reserved_honestly():
    reg = ext.ExtensionRegistry()
    reg.register("model", "glm-dialogue", status="reserved", provider="glm")
    reg.register("role", "vision", status="reserved")
    reg.register("connector", "manus-handoff", status="reserved")
    desc = reg.describe()
    assert desc["totals"]["model"] == 1
    assert all(item["status"] == "reserved" for item in desc["kinds"]["model"])
    assert "不等于已实现" in desc["honest_note"]
    with pytest.raises(ValueError):
        reg.register("unknown", "x")


def test_hallucination_and_archive_sections_present():
    assert "不承诺零幻觉" in ext.HALLUCINATION_DISCLAIMER
    assert "原件或可取回来源" in ext.ARCHIVE_SECTIONS
    note = ext.handoff_note(decision_id="D1", current_stage="synthesize")
    assert note["status"] == "confirmed" and note["sections_expected"]
    assert "不保证" in note["caveat"]
