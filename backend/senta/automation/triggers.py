"""自动化触发器（SDA-AUTO-001/002）：定时/条件/文件变化/任务失败/新信息/资源变化。

触发器只启动评估或通知；高风险动作进入 Approval 队列，不允许隐藏自动执行。
tick() 为纯函数式扫描，便于测试；可选后台线程轮询。
"""

from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Callable

from senta.core.errors import ValidationError
from senta.core.ids import new_automation_id
from senta.domain.automation import Automation, AutomationRun, TriggerKind
from senta.kernel import SdaKernel


class AutomationScheduler:
    def __init__(self, kernel: SdaKernel, notifier: Callable[[str, dict], None] | None = None) -> None:
        self.kernel = kernel
        self.notifier = notifier
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._file_stamps: dict[str, float] = {}

    # ---------- 动作目标归属 ----------

    def _target_project_ids(self, action: dict) -> tuple[list[tuple[str, str, str]], list[str]]:
        """解析动作引用的目标，返回 ([(kind, id, project_id)], 不存在目标)。

        只校验自动化自己的 project_id 不够：动作里写的 plan/decision 可能属于
        别人。目标可以先引用、后创建，所以"不存在"不在这里判死；但"存在却属于
        别的项目"必须当场拒绝。
        """
        targets: list[tuple[str, str, str]] = []
        missing: list[str] = []

        def _lookup(kind: str, business_id: str) -> None:
            try:
                document = self.kernel.docs.get_by_business_id(kind, business_id)
            except Exception:
                missing.append(f"{kind}:{business_id}")
                return
            targets.append((kind, business_id, str(document.get("project_id", ""))))

        decision_id = action.get("decision_id")
        if isinstance(decision_id, str) and decision_id:
            _lookup("decision_context", decision_id)
        plan_id = action.get("plan_id")
        if isinstance(plan_id, str) and plan_id:
            _lookup("execution_plan", plan_id)
        project_id = action.get("target_project_id")
        if isinstance(project_id, str) and project_id:
            try:
                project = self.kernel.get_project(project_id)
                targets.append(("project", project_id, project.project_id))
            except Exception:
                missing.append(f"project:{project_id}")
        return targets, missing

    def validate_action_targets(self, action: dict, project_id: str, automation_id: str = "") -> None:
        """动作目标若已存在，必须属于自动化所在项目；越权直接拒绝并留痕。"""
        targets, missing = self._target_project_ids(action)
        foreign = [t for t in targets if t[2] != project_id]
        if foreign:
            self.kernel.audit.record(
                "automation.target_rejected", project_id=project_id,
                entity_id=automation_id or "",
                payload={"reason": "foreign_target",
                         "targets": [{"kind": k, "id": i} for k, i, _ in foreign]},
            )
            raise ValidationError(
                "自动化动作的目标不属于当前项目，已拒绝",
                details={"field": "action", "reason": "foreign_target",
                         "targets": [{"kind": k, "id": i} for k, i, _ in foreign]},
            )
        if missing:
            # 允许"先配自动化、后建计划"，但如实记下引用尚不存在
            self.kernel.audit.record(
                "automation.target_pending", project_id=project_id,
                entity_id=automation_id or "",
                payload={"targets": missing},
            )

    def _revalidate_targets(self, automation: Automation) -> str:
        """触发时重新核验：目标可能已被移动/删除，旧记录不能绕过创建时的检查。"""
        targets, _missing = self._target_project_ids(automation.action or {})
        for kind, business_id, project_id in targets:
            if project_id != automation.project_id:
                return f"动作目标 {kind}:{business_id} 已不属于当前项目"
        return ""

    # ---------- 注册 ----------

    def create(
        self,
        project_id: str,
        name: str,
        trigger_kind: str,
        trigger_spec: dict,
        action: dict,
    ) -> Automation:
        allowed_triggers = {kind.value for kind in TriggerKind}
        if not isinstance(trigger_kind, str) or trigger_kind not in allowed_triggers:
            raise ValidationError("未知自动化触发类型", details={"allowed": sorted(allowed_triggers)})
        if not isinstance(trigger_spec, dict):
            raise ValidationError("trigger.spec 必须是对象")
        if trigger_kind == TriggerKind.SCHEDULE.value:
            interval = trigger_spec.get("interval_seconds")
            if type(interval) is not int or interval <= 0:
                raise ValidationError(
                    "定时触发必须提供正整数 trigger.spec.interval_seconds；note 不解析为时间规则",
                    details={"field": "trigger.spec.interval_seconds", "manual_tick": True},
                )
        if not isinstance(action, dict):
            raise ValidationError("action 必须是对象")
        if "type" in action and "kind" not in action:
            raise ValidationError("自动化动作使用 action.kind，不支持 action.type")
        action_kind = action.get("kind", "notify")
        if not isinstance(action_kind, str) or action_kind not in {"re_evaluate", "notify", "approval_queue", "pause_plan"}:
            raise ValidationError("未知自动化动作", details={"allowed": ["re_evaluate", "notify", "approval_queue", "pause_plan"]})
        # 创建时就核验动作目标归属（不只是 automation.project_id）
        self.validate_action_targets(action, project_id)
        project = self.kernel._load_project(project_id)
        seq = project.automation_seq + 1
        project.automation_seq = seq
        self.kernel._save_project(project)
        automation = Automation(
            automation_id=new_automation_id(project_id, seq),
            project_id=project_id,
            name=name,
            trigger={"kind": trigger_kind, "spec": trigger_spec},
            action=action,
        )
        self.kernel.docs.save("automation", automation.automation_id, project_id, automation.to_dict())
        self.kernel.audit.record("automation.created", project_id=project_id,
                                 entity_id=automation.automation_id, payload={"trigger": automation.trigger})
        return automation

    def list(self, project_id: str) -> list[Automation]:
        return [
            Automation.model_validate(d)
            for d in self.kernel.docs.list("automation", project_id=project_id, limit=10**6)
        ]

    def pause(self, automation_id: str) -> Automation:
        return self._set_status(automation_id, "paused")

    def resume(self, automation_id: str) -> Automation:
        return self._set_status(automation_id, "active")

    def _set_status(self, automation_id: str, status: str) -> Automation:
        doc = self.kernel.docs.get_by_business_id("automation", automation_id)
        automation = Automation.model_validate(doc)
        automation.status = status
        self.kernel.docs.save("automation", automation_id, automation.project_id, automation.to_dict())
        return automation

    # ---------- 触发检查 ----------

    def _should_fire(self, automation: Automation, now: datetime) -> tuple[bool, str]:
        kind = automation.trigger.get("kind")
        spec = automation.trigger.get("spec", {})
        if kind == TriggerKind.SCHEDULE.value:
            interval = spec.get("interval_seconds") if isinstance(spec, dict) else None
            if type(interval) is not int or interval <= 0:
                return False, "interval 未配置或无效"
            last = automation.last_run_at
            if last is None:
                return True, "首次运行"
            elapsed = (now - datetime.fromisoformat(last)).total_seconds()
            return elapsed >= interval, f"距上次 {elapsed:.0f}s / {interval}s"
        if kind == TriggerKind.CONDITION.value:
            # 条件由调用方经 evaluate_condition 提供：spec: {"metric": "...", "op": "...", "value": ...}
            return False, "条件触发需经 tick(conditions=...) 提供指标"
        if kind == TriggerKind.TASK_FAILURE.value:
            plans = self.kernel.docs.list("execution_plan", project_id=automation.project_id, limit=10**6)
            failed = any(
                str(t.get("status")) == "failed"
                for p in plans for t in p.get("tasks", [])
            )
            return failed, "检测到失败任务"
        if kind == TriggerKind.NEW_INFORMATION.value:
            count = self.kernel.docs.count("evidence", project_id=automation.project_id)
            return count > spec.get("last_seen", 0), f"证据数 {count} / 基线 {spec.get('last_seen', 0)}"
        if kind == TriggerKind.FILE_CHANGE.value:
            import os

            path = spec.get("path", "")
            if not path or not os.path.exists(path):
                return False, "文件不存在"
            stamp = os.path.getmtime(path)
            previous = self._file_stamps.get(path)
            self._file_stamps[path] = stamp
            return previous is not None and stamp != previous, "文件修改时间变化"
        if kind == TriggerKind.RESOURCE_CHANGE.value:
            return False, "资源变化需经 tick(conditions=...) 提供指标"
        return False, f"未知触发类型 {kind}"

    # ---------- 执行 ----------

    def assess_impact(self, automation: Automation, why: str = "") -> dict:
        """F30.2：触发之后先判断"到底影响了什么"，再决定要不要动作。

        很多自动化的坏味道是"一有变化就重算/就通知"，把用户淹在噪音里。
        这里先分清三种影响：影响决策依据、影响执行计划、只是信息更新。
        """
        project_id = automation.project_id
        affected: list[str] = []
        reasons: list[str] = []

        failed_tasks = [
            f"{p.get('plan_id')}/{t.get('task_id')}"
            for p in self.kernel.docs.list("execution_plan", project_id=project_id, limit=10**6)
            for t in p.get("tasks", [])
            if str(t.get("status")) == "failed"
        ]
        if failed_tasks:
            affected.append("execution_plan")
            reasons.append(f"{len(failed_tasks)} 个任务处于失败状态：{failed_tasks[:3]}")

        decisions = self.kernel.list_decisions(project_id)
        if decisions:
            affected.append("decision")
            reasons.append(f"项目内有 {len(decisions)} 个决策，最新为 v{decisions[-1].version}")

        evidence_count = self.kernel.docs.count("evidence", project_id=project_id)
        baseline = (automation.trigger.get("spec") or {}).get("last_seen", 0)
        if evidence_count > baseline:
            affected.append("evidence")
            reasons.append(f"资料从 {baseline} 条增至 {evidence_count} 条")

        if failed_tasks:
            recommendation = "pause_plan"
        elif "decision" in affected:
            recommendation = "re_evaluate"
        else:
            recommendation = "notify_only"

        return {
            "trigger": why,
            "affects_decision": "decision" in affected,
            "affects_plan": "execution_plan" in affected,
            "affected": sorted(set(affected)),
            "reasons": reasons,
            "recommendation": recommendation,
            "should_notify": bool(reasons),
            "note": "先判断影响再动作：只影响信息时不必重算决策，避免制造噪音。",
        }

    def tick(self, now: datetime | None = None, conditions: dict | None = None,
             *, tenant_id: str | None = None) -> list[AutomationRun]:
        """扫描一次激活自动化。

        ``tenant_id`` 供 HTTP 请求调用：仅扫描该认证租户，防止一个租户通过
        ``/automations/tick`` 触发或获知其他租户的自动化。进程内受信调度器
        可省略该参数，继续执行全局周期调度。
        """
        now = now or datetime.utcnow()
        runs: list[AutomationRun] = []
        for project_automations in self._grouped(tenant_id=tenant_id):
            for automation in project_automations:
                if str(automation.status) != "active":
                    continue
                fire, why = self._should_fire(automation, now)
                if conditions and automation.automation_id in conditions:
                    fire = bool(conditions[automation.automation_id])
                    why = "外部条件评估"
                if not fire:
                    continue
                runs.append(self._run(automation, why, now))
        return runs

    def _grouped(self, tenant_id: str | None = None) -> list[list[Automation]]:
        projects = self.kernel.list_projects()
        if tenant_id is not None:
            projects = [project for project in projects if project.tenant_id == tenant_id]
        return [self.list(p.project_id) for p in projects]

    def _run(self, automation: Automation, why: str, now: datetime) -> AutomationRun:
        action = automation.action or {}
        action_kind = action.get("kind", "notify")
        outcome = "skipped"
        impact = self.assess_impact(automation, why)
        detail: dict[str, Any] = {"why": why, "impact": impact}

        # 触发时重新核验目标归属：创建后被移动/删除、或旧记录残留，都不能绕过
        ownership_error = self._revalidate_targets(automation)
        if ownership_error:
            outcome = "failed"
            detail["error"] = ownership_error
            detail["reason"] = "target_ownership"
            self.kernel.audit.record(
                "automation.target_rejected", project_id=automation.project_id,
                entity_id=automation.automation_id,
                payload={"reason": "foreign_target", "error": ownership_error},
            )
        elif action_kind == "re_evaluate":
            decision_id = action.get("decision_id")
            if decision_id:
                result = self.kernel.evaluate_decision(decision_id)
                outcome = "evaluated"
                detail["recommended"] = result.recommended_option_id
        elif action_kind == "notify":
            if self.notifier is None:
                outcome = "unavailable"
                detail.update(delivery_status="unavailable", reason="notifier_not_configured")
            else:
                self.notifier(automation.name, {"automation_id": automation.automation_id,
                                                "why": why, "impact": impact})
                # 仅表示已调用配置的通知器，不是外部送达回执。
                outcome = "notified"
                detail["delivery_status"] = "notifier_called"
        elif action_kind == "approval_queue":
            plan_id = action.get("plan_id")
            if plan_id:
                self.kernel.request_approval(plan_id, action.get("task_id"), f"自动化触发：{why}")
                outcome = "approval_requested"
        elif action_kind == "pause_plan":
            # F30.2：影响执行时先暂停而不是继续跑；恢复需人工确认。
            plan_id = action.get("plan_id")
            if plan_id:
                try:
                    plan = self.kernel.get_plan(plan_id)
                    plan.status = "paused"
                    plan.touch()
                    self.kernel.docs.save("execution_plan", plan_id, plan.project_id, plan.to_dict())
                    self.kernel.audit.record("plan.paused", project_id=plan.project_id,
                                             entity_id=plan_id, payload={"why": why, "impact": impact})
                    outcome = "paused"
                except Exception as exc:  # 计划不存在：如实失败，不假装暂停成功
                    outcome = "failed"
                    detail["error"] = f"暂停失败：{type(exc).__name__}"
            else:
                outcome = "failed"
                detail["error"] = "pause_plan 需要 action.plan_id"
        else:
            outcome = "failed"
            detail["error"] = f"未知动作 {action_kind}"

        automation.last_run_at = now.isoformat()
        automation.run_count += 1
        self.kernel.docs.save("automation", automation.automation_id, automation.project_id, automation.to_dict())

        run = AutomationRun(
            run_id=f"R-{automation.automation_id}-{automation.run_count:04d}",
            automation_id=automation.automation_id,
            project_id=automation.project_id,
            trigger_snapshot=automation.trigger,
            outcome=outcome,
            detail=detail,
        )
        self.kernel.docs.save("automation_run", run.run_id, automation.project_id, run.to_dict())
        self.kernel.audit.record("automation.fired", project_id=automation.project_id,
                                 entity_id=automation.automation_id,
                                 payload={"outcome": outcome, "why": why})
        return run

    def runs(self, project_id: str) -> list[AutomationRun]:
        return [
            AutomationRun.model_validate(d)
            for d in self.kernel.docs.list("automation_run", project_id=project_id, limit=10**6)
        ]

    # ---------- 后台轮询（可选） ----------

    def start_background(self, interval_seconds: int = 5) -> None:
        if self._thread and self._thread.is_alive():
            return

        def loop() -> None:
            while not self._stop.is_set():
                try:
                    self.tick()
                except Exception:
                    pass
                self._stop.wait(interval_seconds)

        self._thread = threading.Thread(target=loop, daemon=True, name="sda-automation")
        self._thread.start()

    def stop_background(self) -> None:
        self._stop.set()
