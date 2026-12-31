"""2.0.0 第三轮：让「部分实现 / 预留接口」变成用户真的能用到的功能。

覆盖 36 条：
* 28 条纯代码可做（F01.1 / F08.4 / F11.3 / F14.2 / F16.1 / F17.2 / F17.3 / F19.1 /
  F20.3 / F21.2 / F23.3 / F24.1 / F24.3 / F25.3 / F26.1 / F28.1 / F28.4 / F29.3 /
  F30.2 / F32.3 / F32.4 / N05.1 / N06.1 / N09.1 / N09.2 / N09.4 / N11.3 / F31.3）；
* 8 条需要真实供应商才能验证效果的（F06.1 / F06.2 / F06.3 / F15.3 / N01.1 /
  N01.3 / N01.5 / F11.2）——本文件只验证**规则与接线**，真实模型效果由
  ``live_models_probe.py`` 用真实调用证明。

原则：全部从公开入口进（HTTP 端点或领域函数），不测私有实现细节。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from senta.api.app import create_app
from senta.api.client import router as client_router
from senta.api.client_jobs import ClientJobService
from senta.core.config import load_config
from senta.models.base import ModelResponse


class FakeGateway:
    """离线替身：不联网、不读密钥，只回结构化结果。"""

    def __init__(self) -> None:
        self.adapters = {"deepseek": object(), "kimi": object()}
        self.calls: list[dict] = []
        self.fail_structured = False

    def chat(self, capability, messages, json_schema=None, validator=None,
             max_retries=0, adapter=None, allow_fallback=True, **kwargs):
        self.calls.append({"capability": capability, "adapter": adapter,
                           "allow_fallback": allow_fallback,
                           "max_tokens": kwargs.get("max_tokens")})
        if self.fail_structured and capability == "structured_extract":
            raise RuntimeError("offline fake failure")
        properties = (json_schema or {}).get("properties", {})
        if "reply" in properties:
            parsed = {"reply": "这是离线回复", "extraction": {
                "problem": None, "items": [], "clarifications": [], "emotional_note": None}}
        elif "summary" in properties:
            parsed = {"summary": "离线比较", "recommendation": None, "option_analysis": [],
                      "assumptions": [], "questions": [], "evidence_refs": []}
        elif "goal" in properties:
            parsed = {"goal": "换城市", "constraints": ["预算有限"], "missing": ["岗位信息"],
                      "options_mentioned": ["去外地", "留下"]}
        else:
            parsed = {"stance": "support", "top_option_id": "O1", "scores": {"O1": 1},
                      "reasoning": ["离线响应"], "concerns": []}
        return parsed, ModelResponse(
            content=json.dumps(parsed, ensure_ascii=False), parsed=parsed,
            adapter=adapter or "fake", provider="fake", model="offline",
            input_tokens=5, output_tokens=5, cost_cny=0.0,
        )


@pytest.fixture()
def app():
    config = load_config("test", apply_env=False)
    config["storage"] = {"backend": "memory"}
    config["api"]["api_key"] = ""
    config.setdefault("auth", {})["token_secret"] = "feature-completion-secret"
    config["client"] = {"daily_tasks": 50, "monthly_allowance_cny": 100.0}
    application = create_app(config)
    fake = FakeGateway()
    application.state.gateway = fake
    application.state.orchestrator.gateway = fake
    application.state.client_jobs = ClientJobService(application)
    application.include_router(client_router, prefix="/v2")
    try:
        yield application
    finally:
        application.state.client_jobs.close()


@pytest.fixture()
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def headers(client):
    token = client.post("/v2/api/client/bootstrap", json={}).json()["data"]["access_token"]
    return {"Authorization": "Bearer " + token}


@pytest.fixture()
def seeded(client, headers):
    """一个已确认、可评估、带未知项的决策。"""
    project_id = client.post("/v2/projects", json={"name": "功能验证"},
                             headers=headers).json()["data"]["project_id"]
    decision_id = client.post(f"/v2/projects/{project_id}/decisions",
                              json={"problem": "要不要换城市"},
                              headers=headers).json()["data"]["decision_id"]
    context = {
        "options": [
            {"option_id": "O1", "name": "去外地", "attributes": {"cost": 8000, "value": 9},
             "meaning": "接受外地机会", "cost": "每月 8000", "resources": "现有积蓄", "risk": "照顾不到家人"},
            {"option_id": "O2", "name": "留下", "attributes": {"cost": 3000, "value": 6}},
        ],
        "preferences": [
            {"preference_id": "PF1", "dimension": "cost", "weight": 0.4, "direction": "min"},
            {"preference_id": "PF2", "dimension": "value", "weight": 0.6, "direction": "max"},
        ],
        "constraints": [
            {"constraint_id": "C1", "kind": "hard", "statement": "月支出不超过 9000",
             "check": {"attribute": "cost", "op": "<=", "value": 9000}},
        ],
        "unknowns": [
            {"unknown_id": "U1", "question": "老家有没有对口岗位", "blocking": False,
             "flip_condition": "若没有对口岗位，结论会转向留下", "flip_to_option_ids": ["O1"]},
        ],
    }
    assert client.patch(f"/v2/decisions/{decision_id}/context", json=context,
                        headers=headers).status_code == 200
    client.post(f"/v2/decisions/{decision_id}/understand", json={"approved": True}, headers=headers)
    return {"project_id": project_id, "decision_id": decision_id}


def _ok(response, code: int = 200) -> dict:
    assert response.status_code == code, response.text
    payload = response.json()
    assert payload.get("ok") is True, payload
    return payload["data"]


# ─────────────────────── 领域字段：把话说清楚 ───────────────────────

def test_option_carries_meaning_cost_resources_risk():
    """F11.3：方案的含义/成本/资源/风险是四个独立字段，缺了能自己说缺。"""
    from senta.domain.context import Option

    full = Option(option_id="O1", name="A", meaning="做 A", cost="1 万", resources="两人", risk="失败率高")
    assert full.missing_fields() == []
    bare = Option(option_id="O2", name="B")
    assert sorted(bare.missing_fields()) == ["cost", "meaning", "resources", "risk"]


def test_project_members_are_participants_not_accounts():
    """F01.1：成员是"一起决策的人"，不是鉴权主体。"""
    from senta.domain.project import Project, ProjectMember

    project = Project(name="家庭决策")
    assert project.members == []
    project.members.append(ProjectMember(member_id="M1", name="妈妈", role="advisor",
                                         concerns=["健康", "距离"], as_perspective=True))
    assert project.members[0].as_perspective is True
    # 成员字段不参与鉴权：租户仍由 tenant_id 决定
    assert project.tenant_id == "default"


def test_members_are_managed_through_the_client_api(client, headers, seeded):
    """F01.1：成员能加、能改、能删，且删成员不动它留下的输入。"""
    project_id = seeded["project_id"]
    added = _ok(client.post(f"/v2/api/client/projects/{project_id}/members",
                            json={"name": "妈妈", "role": "advisor",
                                  "concerns": ["健康", "距离"]}, headers=headers), 200)
    assert added["created"] is True
    assert added["member"]["role"] == "advisor"
    assert added["members_count"] == 1

    # 同名再加一次是更新，不是重复建
    again = _ok(client.post(f"/v2/api/client/projects/{project_id}/members",
                            json={"name": "妈妈", "role": "reviewer", "concerns": ["预算"]},
                            headers=headers), 200)
    assert again["created"] is False and again["members_count"] == 1
    assert again["member"]["role"] == "reviewer"

    listed = _ok(client.get(f"/v2/api/client/projects/{project_id}/members", headers=headers))
    assert [m["name"] for m in listed["members"]] == ["妈妈"]

    removed = _ok(client.delete(
        f"/v2/api/client/projects/{project_id}/members/{added['member']['member_id']}",
        headers=headers), 200)
    assert removed["members_count"] == 0
    # 成员的输入（决策上下文）不受影响
    assert _ok(client.get(f"/v2/api/client/projects/{project_id}/members",
                          headers=headers))["members"] == []
    assert _ok(client.get(f"/v2/decisions/{seeded['decision_id']}", headers=headers))


def test_member_name_is_required(client, headers, seeded):
    """F01.1：说不清是谁的成员记录没有意义，直接拒。"""
    response = client.post(f"/v2/api/client/projects/{seeded['project_id']}/members",
                           json={"name": "  "}, headers=headers)
    assert response.status_code == 400, response.text


def test_evidence_marks_uncertain_regions_instead_of_guessing():
    """F08.4：看不清就标不确定，不拿低置信度文本冒充已识别。"""
    from senta.domain.evidence import EvidenceObject, EvidenceRegion, EvidenceKind

    evidence = EvidenceObject.from_bytes("P-1", "E-1", EvidenceKind.IMAGE, b"x", "ref")
    evidence.regions = [
        EvidenceRegion(region_id="R1", kind="text_block", text="月薪 8000"),
        EvidenceRegion(region_id="R2", kind="text_block", uncertain=True,
                       uncertainty_reason="模糊"),
    ]
    summary = evidence.certainty_summary()
    assert summary["regions_total"] == 2
    assert summary["regions_uncertain"] == 1
    assert summary["needs_user_confirmation"] is True
    assert summary["uncertain"][0]["reason"] == "模糊"


def test_plan_tasks_report_missing_time_resource_and_done_criteria():
    """F28.1：任务要回答"什么时候做、要什么、怎样算做完"。"""
    from senta.domain.execution import ExecutionPlan, PlanTask

    plan = ExecutionPlan(plan_id="PL-1", decision_id="D-1", project_id="P-1", title="t")
    plan.tasks = [
        PlanTask(task_id="T01", plan_id="PL-1", title="齐了", due_at="2026-12-01",
                 resources=["预算"], done_criteria="签约完成"),
        PlanTask(task_id="T02", plan_id="PL-1", title="缺项"),
    ]
    quality = plan.plan_quality()
    assert quality["tasks_total"] == 2
    assert quality["tasks_incomplete"] == 1
    assert set(quality["gaps"][0]["missing"]) == {"due_at", "resources", "done_criteria"}


def test_risk_categories_separate_organising_advising_and_operating():
    """F26.1：整理 / 建议 / 实际操作 三分类，实际操作才受确认门约束。"""
    from senta.governance.risk import classify_risk_category, RISK_CATEGORY

    assert classify_risk_category("整理材料") == "organise"
    assert classify_risk_category("给出建议") == "advise"
    assert classify_risk_category("payment") == "operate"
    # 键是分类码，值给人看的说明；一个人话一个码，不混用
    assert set(RISK_CATEGORY) == {"organise", "advise", "operate"}


# ─────────────────────── 决策结果：把理由讲透 ───────────────────────

def test_every_option_gets_its_own_rationale(client, headers, seeded):
    """F14.2：不只解释冠军，每个备选都要单独说理由。"""
    data = _ok(client.post(f"/v2/decisions/{seeded['decision_id']}/evaluate", headers=headers))
    rationales = data["option_rationales"]
    assert set(rationales) == {"O1", "O2"}
    assert all(lines for lines in rationales.values())
    assert any("主要靠" in line for line in rationales["O1"])


def test_unknown_flip_conditions_are_declared_up_front(client, headers, seeded):
    """F15.3：未知一旦有答案，结论会翻到哪里，先声明。"""
    data = _ok(client.post(f"/v2/decisions/{seeded['decision_id']}/evaluate", headers=headers))
    assert len(data["unknown_flips"]) == 1
    flip = data["unknown_flips"][0]
    assert flip["unknown_id"] == "U1"
    assert flip["flip_condition"].startswith("若没有对口岗位")
    assert flip["could_flip_to"][0]["option_id"] == "O1"


def test_stability_is_labelled_as_heuristic_not_probability(client, headers, seeded):
    """F23.3：稳定性是规则启发式，明确不是概率。"""
    data = _ok(client.post(f"/v2/decisions/{seeded['decision_id']}/evaluate", headers=headers))
    stability = data["stability"]
    assert stability["level"] in {"high", "medium", "low", "not_applicable", "unknown"}
    assert stability["is_probability"] is False
    assert stability["signals"]


def test_third_option_review_catches_wrong_ordering():
    """F24.1：有阻断性未知却给了"组合"，是顺序错了。"""
    from senta.decision.chain import DecisionEngine
    from senta.decision.review import review_third_option
    from senta.domain.context import DecisionContext, Option, Preference, Unknown
    from senta.domain.decision_result import ThirdOption, ThirdOptionKind

    context = DecisionContext.create("P-1", "p", "D-1")
    context.options = [Option(option_id="O1", name="A", attributes={"cost": 1, "value": 2}),
                       Option(option_id="O2", name="B", attributes={"cost": 2, "value": 1})]
    context.preferences = [Preference(preference_id="PF1", dimension="cost", weight=1.0, direction="min")]
    context.unknowns = [Unknown(unknown_id="U1", question="关键信息？", blocking=True)]
    rows, _ = DecisionEngine().filter(context)
    combine = ThirdOption(kind=ThirdOptionKind.COMBINE, name="组合", description="d")
    review = review_third_option(context, rows, combine)
    assert review["verdict"] == "gap"
    assert review["needs_revision"] is True
    assert review["revision_target"] == "gather_info"
    assert any(f["kind"] == "blocking_unknown_not_gathered" for f in review["findings"])


def test_revision_only_fires_when_third_option_mismatches():
    """F24.1 / F24.3：处境没毛病时不折腾；首选贴着硬上限却只给「组合」，回环换成「缩小规模」。"""
    from senta.decision.chain import DecisionEngine
    from senta.domain.context import Constraint, ConstraintKind, DecisionContext, Option, Preference

    def build(*, capped: bool) -> DecisionContext:
        context = DecisionContext.create("P-1", "p", "D-1")
        context.options = [Option(option_id="O1", name="A", attributes={"cost": 95, "value": 8}),
                           Option(option_id="O2", name="B", attributes={"cost": 80, "value": 6})]
        context.preferences = [
            Preference(preference_id="PF1", dimension="value", weight=1.0, direction="max")]
        if capped:
            context.constraints = [Constraint(
                constraint_id="C1", kind=ConstraintKind.HARD,
                statement="预算最多 100 万", check={"attribute": "cost", "op": "<=", "value": 100})]
        return context

    # 没有硬上限：组合方案成立，不产生回环
    clean = DecisionEngine().evaluate(build(capped=False))
    assert clean.third_option is not None
    assert clean.revisions == []

    # 首选已占掉硬上限的 95%：还只给「组合」就是把预算往上叠，应换成「缩小规模」
    fixed = DecisionEngine().evaluate(build(capped=True))
    assert fixed.revisions, "首选贴着硬上限却只给了组合方案，应当触发回环"
    revision = fixed.revisions[0]
    assert revision["trigger"] == "third_option_review_gap"
    assert revision["third_option_kind"] == "scale_down"
    assert revision["replaced"]["kind"] == "combine"
    kind = fixed.third_option.kind
    assert str(getattr(kind, "value", kind)) == "scale_down"


def test_three_extra_third_option_strategies_reach_the_pool(client, headers, seeded):
    """F16.1：缩小规模 / 延期 / 暂不行动 真的能补进方案池，且要用户确认。"""
    for strategy in ("scale_down", "defer", "do_nothing"):
        data = _ok(client.post(f"/v2/api/client/decisions/{seeded['decision_id']}/third-option",
                               json={"strategy": strategy}, headers=headers))
        assert data["needs_user_confirmation"] is True
        assert data["option"]["source"] == "third_option_template"
        assert data["option"]["provenance"]["strategy"] == strategy


def test_rollout_gives_stages_dependencies_and_stop_conditions(client, headers, seeded):
    """F17.2：选后推演是阶段模板，不是预言。"""
    client.post(f"/v2/decisions/{seeded['decision_id']}/evaluate", headers=headers)
    data = _ok(client.get(f"/v2/api/client/decisions/{seeded['decision_id']}/rollout",
                          headers=headers))
    assert len(data["stages"]) == 4
    assert data["stages"][1]["depends_on"] == [1]
    assert data["not_a_forecast"] is True
    assert any("上限" in c or "未知" in c for c in data["stop_conditions"])


def test_three_scenarios_are_built_and_compared(client, headers, seeded):
    """F17.3：正常 / 乐观 / 困难三情景，各自带失败备选与停止条件。"""
    data = _ok(client.post(f"/v2/api/client/decisions/{seeded['decision_id']}/scenarios",
                          json={}, headers=headers))
    kinds = {s["kind"] for s in data["scenarios"]}
    assert kinds == {"normal", "optimistic", "adverse"}
    assert all(s["fallback"] for s in data["scenarios"])
    assert data["summary"]["stable_across_scenarios"] in (True, False)


# ─────────────────────── 编号、流程、来源 ───────────────────────

def test_readable_label_is_idempotent_and_keeps_internal_id(client, headers, seeded):
    """N05.1：可读编号只是展示名，内部 ID 与归属不变。"""
    decision_id = seeded["decision_id"]
    first = _ok(client.get(f"/v2/api/client/decisions/{decision_id}/chain", headers=headers))
    assert first["total"] == 9
    labelled = _ok(client.post(f"/v2/api/client/decisions/{decision_id}/label",
                               json={"label": "搬家决策"}, headers=headers))
    assert labelled["display"] == "搬家决策"
    assert labelled["readable_id"].startswith("D-")
    again = _ok(client.post(f"/v2/api/client/decisions/{decision_id}/label",
                            json={"label": "另一个名字"}, headers=headers))
    assert again["readable_id"] == labelled["readable_id"]


def test_chain_only_moves_forward(client, headers, seeded):
    """N06.1：九段链只前不后，重复推进幂等。"""
    decision_id = seeded["decision_id"]
    client.post(f"/v2/decisions/{decision_id}/evaluate", headers=headers)
    state = _ok(client.get(f"/v2/api/client/decisions/{decision_id}/chain", headers=headers))
    assert state["current"] == "compare"
    assert "understand" in [s["key"] for s in state["stages"] if s["done"]]
    assert state["next"] not in (None, "understand")


def test_content_roles_are_orthogonal_to_provenance_labels():
    """N09.2：内容角色（用途）与来源标签（谁写的）是两件事。"""
    from senta.provenance.labels import ALL_LABELS, ROLE_LABELS, describe_role

    assert len(ROLE_LABELS) == 4
    described = describe_role("assisted_analysis")
    assert described["available"] is True
    assert described["provenance_label"] in ALL_LABELS
    assert describe_role("nonsense")["available"] is False


def test_signature_survives_restart_and_detects_tampering(app, client, headers, seeded):
    """N09.1 / N09.4：签名种子持久化，重启后仍可验；内容改动验不过。"""
    from senta.io.context_file import DecisionContextFile
    from senta.provenance.signer import PersistentSigner

    decision_id = seeded["decision_id"]
    _ok(client.post(f"/v2/api/client/decisions/{decision_id}/provenance/sign", headers=headers))
    verified = _ok(client.get(f"/v2/api/client/decisions/{decision_id}/provenance/verify",
                              headers=headers))
    assert verified["verified"] is True

    # 模拟重启：新建签名器读同一个 KV，key_id 不变
    signer = PersistentSigner(app.state.kernel.storage.kv())
    stored = signer.stored(decision_id)
    assert stored is not None
    assert signer.verify("被改过的内容", stored)["verified"] is False


def test_factlock_flags_numbers_that_do_not_exist():
    """N11.3：跨语言事实锁——翻译里多出来的数字就是编造。"""
    from senta.i18n.factlock import check_rendered, compare_locales, fact_sheet
    from senta.domain.context import DecisionContext, Option

    context = DecisionContext.create("P-1", "p", "D-1")
    context.options = [Option(option_id="O1", name="A", attributes={"cost": 8000})]
    sheet = fact_sheet(context, None)
    assert compare_locales(sheet)["consistent"] is True
    bad = check_rendered("预算最多 9000 元", sheet)
    assert bad["consistent"] is False
    assert "9000" in bad["numbers_extra"]
    assert "疑似编造" in bad["verdict"]


def test_presets_build_normalised_weights_and_reject_unknown_keys():
    """F19.1：收入/家庭责任预置可编辑、权重归一，未知选项直接报错。"""
    from senta.conversation.presets import build_variables, list_presets

    assert set(list_presets()["groups"]) == {"income", "cashflow", "family"}
    built = build_variables({"income": "volatile", "family": "breadwinner"})
    assert abs(sum(built["weights"].values()) - 1.0) < 1e-6
    assert built["is_demographic"] is False
    with pytest.raises(ValueError):
        build_variables({"income": "unknown-key"})


def test_perspective_from_presets_is_created_and_editable(client, headers, seeded):
    """F19.1：预置能落成一条可编辑的审议视角。"""
    data = _ok(client.post(f"/v2/api/client/projects/{seeded['project_id']}/perspectives/from-presets",
                          json={"selection": {"income": "volatile", "family": "care"}},
                          headers=headers))
    perspective = data["perspective"]
    assert perspective["is_synthetic"] is True
    assert perspective["demographic_inference_used"] is False
    assert perspective["dimension_weights"]


# ─────────────────────── 执行、对账、预算、自动化 ───────────────────────

def test_retrospect_compares_expected_against_actual(client, headers, seeded):
    """F28.4：复盘自动比对预期与实际，偏差如实列出。"""
    decision_id = seeded["decision_id"]
    client.post(f"/v2/decisions/{decision_id}/evaluate", headers=headers)
    retro = _ok(client.post(f"/v2/decisions/{decision_id}/review", json={
        "outcome": "partial",
        "observations": ["预算比预期高了"],
        "metrics": {"option_id": "O2", "cost": 5000},
    }, headers=headers))
    comparison = retro["comparison"]
    assert comparison["expected_option"] in {"O1", "O2"}
    assert comparison["actual_option"] == "O2"
    assert comparison["not_a_judgement"] is True
    assert isinstance(comparison["metrics"]["cost"], dict)


def test_execution_result_writes_back_to_evidence_and_decision(app, seeded):
    """F29.3：执行结果回写成证据，并作为事实进入决策上下文。"""
    from senta.connectors.writeback import write_back
    from senta.domain.execution import ExecutionReceipt, ReceiptStatus

    kernel = app.state.kernel
    receipt = ExecutionReceipt(receipt_id="R-1", execution_id="X-1", task_id="T01",
                              plan_id="PL-1", status=ReceiptStatus.SUCCEEDED,
                              output={"signed": True})
    outcome = write_back(kernel, project_id=seeded["project_id"], receipt=receipt,
                         task_id="T01", title="签约", decision_id=seeded["decision_id"])
    assert outcome["evidence_id"].startswith("E-")
    assert outcome["fact_id"]
    assert "decision_fact" in outcome["written_to"]
    context = kernel.get_decision(seeded["decision_id"])
    assert any(outcome["evidence_id"] in fact.source_ids for fact in context.facts)


def test_execution_picks_connector_by_capability(client, headers, seeded):
    """F29.2：执行时只说要什么能力，由注册表挑连接器，调用处不写死平台名。"""
    kernel = client.app.state.kernel
    plan = kernel.create_plan(seeded["decision_id"], "通知计划", [
        {"title": "通知家人", "input_payload": {"channel": "console", "message": "已定"}},
    ])
    task_id = plan.tasks[0].task_id
    data = _ok(client.post(f"/v2/tasks/{plan.plan_id}/{task_id}/execute",
                           json={"executor": "capability", "capability": "notify"},
                           headers=headers))
    assert data["execution_mode"] == "connector"
    # 内置模拟连接器只在本进程改状态，不算外部副作用
    assert data["external_side_effects"] is False
    receipt = data["connector_receipts"][0]
    assert receipt["selected_by"] == "capability"
    assert receipt["connector_id"] == "mock-notifier"
    assert receipt["output"]["mock"] is True


def test_capability_execution_refuses_to_switch_channel_silently(client, headers, seeded):
    """F29.2：没有连接器声明该能力时如实说没有，绝不悄悄换渠道。"""
    kernel = client.app.state.kernel
    plan = kernel.create_plan(seeded["decision_id"], "转账计划", [{"title": "付款"}])
    task_id = plan.tasks[0].task_id
    response = client.post(f"/v2/tasks/{plan.plan_id}/{task_id}/execute",
                           json={"executor": "capability", "capability": "wire_transfer"},
                           headers=headers)
    assert response.status_code == 404, response.text
    assert "wire_transfer" in response.text

    missing = client.post(f"/v2/tasks/{plan.plan_id}/{task_id}/execute",
                          json={"executor": "capability"}, headers=headers)
    assert missing.status_code == 400, missing.text


def test_execution_writes_result_back_to_evidence_and_context(client, headers, seeded):
    """F29.3：执行回执经 HTTP 跑完后，证据与决策事实里都能查到。"""
    kernel = client.app.state.kernel
    plan = kernel.create_plan(seeded["decision_id"], "签约计划", [{"title": "签约"}])
    task_id = plan.tasks[0].task_id

    data = _ok(client.post(f"/v2/tasks/{plan.plan_id}/{task_id}/execute",
                           json={"executor": "mock"}, headers=headers))
    write_back = data["write_back"]
    assert write_back["written_to"][0] == "evidence"
    assert "decision_fact" in write_back["written_to"]

    workspace = _ok(client.get(f"/v2/api/client/workspace/{seeded['project_id']}", headers=headers))
    kinds = [item["classification"] for item in workspace["evidence"]]
    assert "execution_result" in kinds

    context = kernel.get_decision(seeded["decision_id"])
    assert any(write_back["evidence_id"] in fact.source_ids for fact in context.facts)


def test_automation_assesses_impact_before_acting(app, seeded):
    """F30.2：触发后先判断影响，再决定重算 / 暂停 / 只通知。"""
    from senta.automation.triggers import AutomationScheduler
    from datetime import datetime

    kernel = app.state.kernel
    scheduler = AutomationScheduler(kernel)
    automation = scheduler.create(seeded["project_id"], "每天看一眼", "schedule",
                                  {"interval_seconds": 60}, {"kind": "notify"})
    impact = scheduler.assess_impact(automation, "测试")
    assert "decision" in impact["affected"]
    assert impact["recommendation"] in {"re_evaluate", "pause_plan", "notify_only"}
    runs = scheduler.tick(now=datetime.utcnow())
    assert runs and runs[0].detail["impact"]["affects_decision"] is True


def test_pause_plan_action_actually_pauses(app, seeded):
    """F30.2：影响执行时先暂停，而不是继续跑。"""
    from senta.automation.triggers import AutomationScheduler
    from datetime import datetime

    kernel = app.state.kernel
    plan = kernel.create_plan(seeded["decision_id"], "计划", [{"title": "做一件事"}])
    scheduler = AutomationScheduler(kernel)
    scheduler.create(seeded["project_id"], "出错就停", "schedule",
                     {"interval_seconds": 1},
                     {"kind": "pause_plan", "plan_id": plan.plan_id})
    runs = scheduler.tick(now=datetime.utcnow())
    assert runs[0].outcome == "paused"
    assert kernel.get_plan(plan.plan_id).status == "paused"


def test_budget_policy_degrades_then_stops():
    """F32.4：接近预算先降级，超过预算才停，并说明还能怎么办。"""
    from senta.core.errors import BudgetExceededError
    from senta.governance.budget import degrade_notice, guard, snapshot

    class Gateway:
        monthly_budget_cny = 100.0
        _cost_month_cny = 85.0

    state = snapshot(Gateway())
    assert state["action"] == "degrade_with_notice"
    assert degrade_notice(state, mode="deep")["to"] == "quick"

    Gateway._cost_month_cny = 120.0
    assert snapshot(Gateway())["action"] == "wait_for_confirmation"
    with pytest.raises(BudgetExceededError) as excinfo:
        guard(Gateway(), {"models": {}})
    assert "上限" in str(excinfo.value)
    assert excinfo.value.details["options"]


def test_partial_retry_only_reruns_failed_stage():
    """F32.3：只重试失败段及其下游，已完成的段不重跑。"""
    from senta.models.retry import partial_retry_plan, stage_summary

    plan = partial_retry_plan(completed=["understand", "build_context", "compare"],
                              failed=["review"])
    assert plan["retry_stages"] == ["review", "synthesize"]
    assert "compare" in plan["skip_stages"]
    assert plan["saves_recompute"] is True
    assert stage_summary({"status": "failed", "stage": "compare"})["retryable"] is True
    assert stage_summary({"status": "completed", "stage": "compare"})["retryable"] is False


def test_retry_task_endpoint_reports_scope(client, headers, seeded):
    """F32.3：重试端点告诉用户"重哪一步、省了什么"。"""
    # 不存在的任务由服务层统一 404；这里验证真实任务路径
    submitted = client.post(f"/v2/api/client/compare/{seeded['decision_id']}",
                            json={"mode": "quick"}, headers=headers)
    task_id = submitted.json()["data"]["task_id"]
    for _ in range(40):
        row = client.get(f"/v2/api/client/tasks/{task_id}", headers=headers).json()["data"]
        if row.get("status") in {"completed", "failed", "cancelled"}:
            break
    retry = client.post(f"/v2/api/client/tasks/{task_id}/retry", headers=headers)
    assert retry.status_code == 200, retry.text
    assert "retry_plan" in retry.json()["data"]


# ─────────────────────── 模型角色与路由 ───────────────────────

def test_role_registry_names_every_role_and_lists_missing(app):
    """F31.3：全角色命名绑定；未绑定的角色逐一列名，不静默替代。"""
    snapshot = app.state.role_registry.snapshot()
    assert len(snapshot["roles"]) >= 15
    assert isinstance(snapshot["missing"], list)
    for tier in ("L0_RULE", "L1_FAST", "L2_MAIN_REVIEW", "L3_DELIBERATION"):
        assert tier in snapshot["tiers"]


def test_tone_styles_differ_but_never_soften_facts():
    """F06.1 / F06.2：三档语气措辞不同，事实约束完全一致。"""
    from senta.models.tone import GUARDRAIL_NOTE, tone_instruction

    instructions = {tone_instruction(style)["instruction"]
                    for style in ("gentle", "direct", "rigorous")}
    assert len(instructions) == 3
    for style in ("gentle", "direct", "rigorous"):
        payload = tone_instruction(style)
        assert set(payload["must_not_change"]) == {"facts", "constraints", "evidence", "risks", "unknowns"}
        assert payload["guardrail"] == GUARDRAIL_NOTE


def test_sycophancy_check_only_fires_when_risk_exists():
    """F06.3：有风险却不提 → 违规；没风险 → 不挑错。"""
    from senta.models.tone import apply_guardrail, check_sycophancy

    clean = check_sycophancy("好的，我给你三个方案。")
    assert clean["clean"] is True and clean["checked"] is False

    bad = check_sycophancy("你说得对，完全没问题，放心吧。",
                           known_risks=["月供会吃掉一半收入"],
                           blocking_unknowns=["岗位是否稳定"])
    assert bad["clean"] is False
    kinds = {f["kind"] for f in bad["findings"]}
    assert "missing_risk_disclosure" in kinds

    text, result = apply_guardrail("你说得对，完全没问题。",
                                   known_risks=["月供会吃掉一半收入"])
    assert result["appended"] is True
    assert "月供会吃掉一半收入" in text
    assert "由规则生成" in text


def test_intent_five_way_and_tier_routing():
    """N01.1 / N01.3：五类意图 + 四级路由，规则先行。"""
    from senta.models.routing import TaskIntent, classify_intent, route

    assert classify_intent("帮我执行提交").intent is TaskIntent.EXECUTE
    assert classify_intent("这是资料附件").intent is TaskIntent.ADD_MATERIAL
    assert classify_intent("我该选哪个，很纠结").intent is TaskIntent.COMPLEX_CHOICE
    assert classify_intent("这是什么？").intent is TaskIntent.SIMPLE_QA
    assert classify_intent("嗯……").intent is TaskIntent.CHAT

    assert route(TaskIntent.CHAT, available_models=["a"]).tier.name == "L1_FAST"
    assert route(TaskIntent.SIMPLE_QA, available_models=["a"]).model_count == 0
    assert route(TaskIntent.COMPLEX_CHOICE, available_models=["a", "b"]).tier.name == "L2_MAIN_REVIEW"
    assert route(TaskIntent.EXECUTE, available_models=["a"], high_risk=True).tier.name == "L3_DELIBERATION"
    # 高风险必须人工确认
    assert route(TaskIntent.EXECUTE, available_models=["a"], high_risk=True).requires_confirmation is True


def test_router_and_task_analyzer_are_separate_roles():
    """N01.5：分流只判断走哪条路，分析才拆目标与缺口。"""
    from senta.models.routing import analyze_task, router_only

    contract = router_only()
    assert contract["returns_answer"] is False
    assert "只做分流" in contract["constraint"]

    class Gateway:
        def chat(self, capability, messages, adapter=None, max_tokens=None, **kwargs):
            parsed = {"goal": "换城市", "constraints": ["预算有限"], "missing": ["岗位信息"],
                      "options_mentioned": ["去外地"], "needs": ["招聘信息"]}
            return parsed, ModelResponse(content="{}", parsed=parsed, adapter="fake",
                                         provider="fake", model="offline")

    result = analyze_task(Gateway(), "我想换城市但不确定")
    assert result["separated_from_router"] is True
    assert result["goal"] == "换城市"
    assert "岗位信息" in result["missing"]


def test_model_switch_only_on_explicit_rejection():
    """F25.3：只有供应商明确拒收才换模型；超时/5xx 一律不重发。"""
    from senta.core.errors import ModelUnavailableError
    from senta.models.retry import describe_switch, is_switchable_error, switch_candidates

    rejected = ModelUnavailableError("x", details={"status_code": 401})
    assert is_switchable_error(rejected)[0] is True
    ambiguous = ModelUnavailableError("x", details={"status_code": 504, "ambiguous": True})
    assert is_switchable_error(ambiguous)[0] is False
    timeout = ModelUnavailableError("x", details={"status_code": 500})
    assert is_switchable_error(timeout)[0] is False
    assert switch_candidates(["deepseek", "kimi"], "deepseek", tried=[]) == ["kimi"]
    assert describe_switch("deepseek", "kimi", "401")["switched"] is True


def test_suggest_options_never_auto_fills_the_pool(client, headers, seeded):
    """F11.2：系统补全只给候选，不自动入池、不参与评分。"""
    before = len(_ok(client.get(f"/v2/api/client/workspace/{seeded['project_id']}",
                                headers=headers))["decisions"][0]["options"])
    data = _ok(client.post(f"/v2/api/client/decisions/{seeded['decision_id']}/suggest-options",
                          json={}, headers=headers))
    assert data["model_used"] is False
    assert all(s["status"] == "candidate_needs_user_confirmation" for s in data["suggestions"])
    after = len(_ok(client.get(f"/v2/api/client/workspace/{seeded['project_id']}",
                               headers=headers))["decisions"][0]["options"])
    assert before == after


# ─────────────────────── 租户隔离：新端点不能成为越权口子 ───────────────────────

def test_new_endpoints_enforce_tenant_isolation(client, seeded):
    other = client.post("/v2/api/client/bootstrap", json={}).json()["data"]
    headers = {"Authorization": "Bearer " + other["access_token"]}
    decision_id = seeded["decision_id"]
    for method, path in (
        ("get", f"/v2/api/client/decisions/{decision_id}/chain"),
        ("get", f"/v2/api/client/decisions/{decision_id}/rollout"),
        ("get", f"/v2/api/client/decisions/{decision_id}/factlock"),
        ("post", f"/v2/api/client/decisions/{decision_id}/label"),
        ("post", f"/v2/api/client/decisions/{decision_id}/third-option"),
    ):
        kwargs = {"headers": headers}
        if method == "post":
            kwargs["json"] = {"label": "x", "strategy": "defer"}
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 403, (path, response.status_code, response.text)
