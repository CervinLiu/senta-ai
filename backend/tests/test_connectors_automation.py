"""连接器、执行器与自动化测试。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from senta.agent import MockExecutor, PlanBuilder
from senta.automation import AutomationScheduler
from senta.connectors import ToolInvoker, build_default_registry
from senta.connectors.registry import ConnectorRegistry, CredentialProvider, PermissionScope
from senta.core.errors import HighRiskBlockedError, NotFoundError, PermissionDeniedError
from senta.kernel import SdaKernel
from senta.storage.base import MemoryStorageAdapter


def make_kernel() -> SdaKernel:
    return SdaKernel(
        config={"profile": "test", "storage": {"backend": "memory"},
                "decision": {"hard_constraint_action": "eliminate"},
                "api": {}, "logging": {}, "governance": {}},
        storage=MemoryStorageAdapter(),
    )


@pytest.fixture
def kernel() -> SdaKernel:
    return make_kernel()


@pytest.fixture
def evaluated(kernel):
    """一个已评估的决策。"""
    project = kernel.create_project("连接器项目")
    decision = kernel.create_decision(project.project_id, "选方案")
    from senta.domain.context import Constraint, ConstraintKind, Option, Preference

    kernel.update_decision_context(
        decision.decision_id,
        {
            "options": [
                Option(option_id="O1", name="A", attributes={"budget": 4000, "value": 60, "risk": 20, "feasibility": 90, "weeks": 2}),
                Option(option_id="O2", name="B", attributes={"budget": 9000, "value": 90, "risk": 40, "feasibility": 80, "weeks": 3}),
            ],
            "preferences": [
                Preference(preference_id="P1", dimension="value", weight=0.4, direction="max"),
                Preference(preference_id="P2", dimension="cost", weight=0.3, direction="min"),
                Preference(preference_id="P3", dimension="risk", weight=0.3, direction="min"),
            ],
            "constraints": [
                Constraint(constraint_id="C1", kind=ConstraintKind.HARD, statement="预算<=10000",
                           check={"attribute": "budget", "op": "<=", "value": 10000}),
            ],
        },
    )
    result = kernel.evaluate_decision(decision.decision_id)
    return kernel, project, decision, result


# ---------- 注册表与凭据 ----------

def test_registry_lists_capabilities_without_secrets():
    registry, _, _ = build_default_registry()
    capabilities = registry.list_capabilities()
    ids = {c["connector_id"] for c in capabilities}
    assert "mock-notifier" in ids and "mock-hardware-bridge" in ids
    # 不泄露凭据
    for entry in capabilities:
        assert entry["has_credentials"] is False


def test_credential_provider_reads_namespaced_env():
    provider = CredentialProvider(env={"SDA_CONN_MOCK_NOTIFIER_TOKEN": "secret"})
    assert provider.get("mock-notifier", "token") == "secret"
    assert provider.has("mock-notifier", "token") is True
    assert provider.has("mock-notifier", "password") is False


def test_permission_scope_rejects_undeclared():
    registry, _, _ = build_default_registry()
    manifest = registry.get("mock-notifier")
    scope = PermissionScope(allowed={"notify:internal"})
    scope.check(manifest, ["notify:internal"])  # 不抛错
    with pytest.raises(PermissionDeniedError):
        scope.check(manifest, ["email:send"])


# ---------- ToolInvoker ----------

def test_invoker_success_with_receipt():
    registry, notifier, _ = build_default_registry()
    invoker = ToolInvoker(registry)
    receipt = invoker.invoke("mock-notifier", {"message": "测试"}, scopes=["notify:internal"], approved=True)
    assert receipt["status"] == "succeeded"
    assert receipt["output"]["mock"] is True
    assert receipt["compensation"] == {"action": "none"}


def test_invoker_idempotency_replay():
    registry, notifier, _ = build_default_registry()
    invoker = ToolInvoker(registry)
    payload = {"message": "同一条"}
    first = invoker.invoke("mock-notifier", payload, scopes=["notify:internal"], approved=True, idempotency_key="k1")
    second = invoker.invoke("mock-notifier", payload, scopes=["notify:internal"], approved=True, idempotency_key="k1")
    assert second["idempotent_replay"] is True
    assert len(notifier.sent) == 1  # 只执行一次


def test_invoker_risk_confirmation_gate():
    registry, _, hardware = build_default_registry()
    invoker = ToolInvoker(registry)
    with pytest.raises(PermissionDeniedError):
        invoker.invoke("mock-hardware-bridge", {"action": "reset"}, scopes=["hardware:write"], approved=False)
    receipt = invoker.invoke("mock-hardware-bridge", {"action": "open_gate"}, scopes=["hardware:write"], approved=True)
    assert receipt["status"] == "succeeded"
    assert hardware.state["gate"] == "open"


def test_invoker_internal_mock_exempt_from_external_block():
    """内置模拟连接器不视为外部执行：competition 下仍可演示，但确认门照常有效。"""
    registry, _, hardware = build_default_registry()
    invoker = ToolInvoker(registry, external_execution_allowed=False)
    receipt = invoker.invoke("mock-hardware-bridge", {"action": "open_gate"},
                             scopes=["hardware:write"], approved=True)
    assert receipt["status"] == "succeeded"
    assert hardware.state["gate"] == "open"
    # 豁免的只是"外部执行开关"，不是确认门
    with pytest.raises(PermissionDeniedError):
        invoker.invoke("mock-hardware-bridge", {"action": "open_gate"},
                       scopes=["hardware:write"], approved=False)


def test_invoker_blocks_external_connector_in_competition_profile():
    """真实外部连接器（非 internal mock）在 competition Profile 下一律阻断。"""
    from senta.domain.connector import ConnectorManifest, RiskLevel

    registry, _, _ = build_default_registry()
    registry.register(
        ConnectorManifest(
            connector_id="external-mailer",
            name="外部邮件服务",
            capabilities=["send_email"],
            permission_scopes=["email:send"],
            data_destination="external_smtp",
            timeout_seconds=5,
            retry=1,
            idempotent=True,
            compensation={"action": "none"},
            risk_level=RiskLevel.HIGH,
            provider="external-vendor",
        ),
        lambda payload, timeout=30: {"sent": True},
    )
    invoker = ToolInvoker(registry, external_execution_allowed=False)
    with pytest.raises(HighRiskBlockedError):
        invoker.invoke("external-mailer", {"to": "a@b.c"}, scopes=["email:send"], approved=True)


def test_invoker_compensation():
    registry, _, hardware = build_default_registry()
    invoker = ToolInvoker(registry)
    invoker.invoke("mock-hardware-bridge", {"action": "open_gate"}, scopes=["hardware:write"], approved=True)
    result = invoker.compensate("mock-hardware-bridge", {})
    assert result["status"] == "compensated"
    assert hardware.state["gate"] == "closed"


def test_invoker_unknown_connector():
    invoker = ToolInvoker(build_default_registry()[0])
    with pytest.raises(NotFoundError):
        invoker.invoke("no-such", {})


# ---------- 计划与执行 ----------

def test_plan_builder_generates_tasks_and_hardware(evaluated):
    kernel, project, decision, result = evaluated
    builder = PlanBuilder(kernel)
    plan = builder.build_from_result(decision.decision_id, result)
    assert len(plan.tasks) >= 4
    hardware_tasks = [t for t in plan.tasks if str(t.owner_kind) == "connector"]
    assert hardware_tasks and hardware_tasks[0].owner_id == "mock-hardware-bridge"
    assert plan.stop_conditions


def test_plan_execution_with_mock_executor(evaluated):
    kernel, project, decision, result = evaluated
    builder = PlanBuilder(kernel)
    plan = builder.build_from_result(decision.decision_id, result)
    executor = MockExecutor()
    receipt = kernel.execute_task(plan.plan_id, "T01", executor=executor, approved=True)
    assert str(receipt.status) == "succeeded"
    assert executor.log


# ---------- 自动化 ----------

def test_automation_task_failure_trigger(evaluated):
    kernel, project, decision, result = evaluated
    scheduler = AutomationScheduler(kernel, notifier=lambda name, payload: None)
    automation = scheduler.create(
        project.project_id, "失败重评", "task_failure", {},
        {"kind": "re_evaluate", "decision_id": decision.decision_id},
    )
    # 制造一个失败任务
    plan = kernel.create_plan(decision.decision_id, "会失败的计划",
                              tasks=[{"title": "必败", "owner_kind": "human", "risk_level": "low"}])
    kernel.execute_task(plan.plan_id, "T01", executor=lambda p: (_ for _ in ()).throw(RuntimeError("boom")), approved=True)
    runs = scheduler.tick()
    assert runs and runs[0].outcome == "evaluated"
    assert scheduler.runs(project.project_id)


def test_automation_notify_action(evaluated):
    kernel, project, decision, result = evaluated
    notifications = []
    scheduler = AutomationScheduler(kernel, notifier=lambda name, payload: notifications.append(name))
    scheduler.create(project.project_id, "定时通知", "schedule",
                     {"interval_seconds": 60}, {"kind": "notify"})
    runs = scheduler.tick(now=datetime.utcnow())
    assert runs and runs[0].outcome == "notified"
    assert notifications == ["定时通知"]
    # 未到间隔不触发
    runs2 = scheduler.tick(now=datetime.utcnow() + timedelta(seconds=10))
    assert runs2 == []


def test_automation_pause_resume(evaluated):
    kernel, project, decision, result = evaluated
    scheduler = AutomationScheduler(kernel)
    automation = scheduler.create(project.project_id, "定时", "schedule",
                                  {"interval_seconds": 1}, {"kind": "notify"})
    scheduler.pause(automation.automation_id)
    runs = scheduler.tick(now=datetime.utcnow())
    assert runs == []
    scheduler.resume(automation.automation_id)
    runs2 = scheduler.tick(now=datetime.utcnow())
    assert runs2


def test_automation_new_information_trigger(evaluated):
    kernel, project, decision, result = evaluated
    kernel.register_evidence(project.project_id, "text", b"new-info", title="新资料")
    scheduler = AutomationScheduler(kernel)
    scheduler.create(project.project_id, "新资料重评", "new_information",
                     {"last_seen": 0}, {"kind": "re_evaluate", "decision_id": decision.decision_id})
    runs = scheduler.tick()
    assert runs and runs[0].outcome == "evaluated"
