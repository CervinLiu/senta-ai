"""Decision Context File：JSON / Markdown / brief 导入导出（SDA-API-002）。

导出包含决策上下文、结果、分支、计划与确认记录；导入做 schema 版本校验。
"""

from __future__ import annotations

import json
import threading
from typing import Any

from senta.core.errors import ValidationError
from senta.core.versioning import require_compatible
from senta.framework.extensions import (
    ARCHIVE_SECTIONS,
    HALLUCINATION_DISCLAIMER,
    describe_support,
)
from senta.kernel import SdaKernel


# 并发导入的编号分配必须原子：先 count 再 save 的窗口里，另一请求会拿到同一个号。
_IMPORT_LOCK = threading.Lock()


def _opinion_reasoning(opinion: dict) -> str:
    """少数意见的理由既可能是字符串也可能是列表，导出时统一成一行可读文本。"""
    reasoning = opinion.get("reasoning")
    if isinstance(reasoning, list):
        return "；".join(str(item) for item in reasoning) or "未说明理由"
    return str(reasoning or "").strip() or "未说明理由"


class DecisionContextFile:
    def __init__(self, kernel: SdaKernel) -> None:
        self.kernel = kernel

    # ---------- 档案章节核对（F33.2） ----------

    def _archive_check(self, decision, result, data: dict) -> dict:
        """逐章核对档案里到底有什么，缺的如实说缺，不假装导全了。

        只用确定信息判断；无法从数据判断的章节标 ``unknown``，不做猜测。
        """
        evidence_ids = list(getattr(result, "evidence_refs", None) or [])
        has_plans = bool(data.get("plans"))
        has_scenarios = bool(data.get("scenarios"))
        status = str(getattr(decision, "status", "")).split(".")[-1].lower()
        checks = {
            "背景": bool(decision.problem),
            "目标": bool(decision.goals),
            "候选方案": bool(decision.options),
            "来源/证据": bool(evidence_ids),
            "推荐": bool(getattr(result, "recommended_option_id", None)),
            "分歧/少数意见": any(
                (d.get("dissent") or {}).get("minority_opinions")
                or (d.get("consensus") or {}).get("minority_opinions")
                or (d.get("consensus") or {}).get("disagreements")
                for d in data.get("deliberations") or []
            ),
            "风险": bool(getattr(result, "risks", None)),
            "未知": bool(decision.unknowns),
            "确认状态": status not in {"", "draft"},
            "执行计划": has_plans,
            "复盘": any(
                (r.get("lessons") or r.get("actual_result") or r.get("observations"))
                for r in data.get("retrospects") or []
            ),
            "原件或可取回来源": None,  # 需逐份查 evidence.raw_ref，见下方补齐
        }
        # 原件：证据里至少有一条带 raw_ref 才算可取回
        error_note = ""
        try:
            evidences = [
                e for e in self.kernel.list_evidence(decision.project_id)
                if e.evidence_id in evidence_ids
            ]
            checks["原件或可取回来源"] = any(bool(getattr(e, "raw_ref", "")) for e in evidences)
        except Exception as exc:  # 证据读取失败不应阻断导出，但要说清为什么判不出来
            checks["原件或可取回来源"] = None
            error_note = f"{type(exc).__name__}: {exc}"

        return {
            "sections": list(ARCHIVE_SECTIONS),
            "present": [k for k, v in checks.items() if v is True],
            "empty": [k for k, v in checks.items() if v is False],
            "unknown": [k for k, v in checks.items() if v is None],
            "note": "empty 表示当前档案确实没有该内容，不是导出时遗漏；unknown 表示无法从现有字段判断。",
            "scenario_branches_present": has_scenarios,
            "errors": [error_note] if error_note else [],
        }

    # ---------- 导出 ----------

    def build(self, decision_id: str) -> dict:
        decision = self.kernel.get_decision(decision_id)
        result = self.kernel.get_result(decision_id)
        branches = [
            b for b in (
                __import__("senta.domain.decision_result", fromlist=["DecisionBranch"]).DecisionBranch.model_validate(d)
                for d in self.kernel.docs.list("decision_branch", project_id=decision.project_id, limit=10**6)
            )
            if b.decision_id == decision_id
        ]
        scenarios = [
            s for s in (
                __import__("senta.domain.decision_result", fromlist=["Scenario"]).Scenario.model_validate(d)
                for d in self.kernel.docs.list("scenario", project_id=decision.project_id, limit=10**6)
            )
            if s.decision_id == decision_id
        ]
        plans = [
            p for p in (
                __import__("senta.domain.execution", fromlist=["ExecutionPlan"]).ExecutionPlan.model_validate(d)
                for d in self.kernel.docs.list("execution_plan", project_id=decision.project_id, limit=10**6)
            )
            if p.decision_id == decision_id
        ]
        deliberations = [
            d for d in self.kernel.docs.list("deliberation", project_id=decision.project_id, limit=10**6)
            if d.get("decision_id") == decision_id
        ]
        deliberation_ids = {d.get("deliberation_id") for d in deliberations}
        consensus_rows = [
            c for c in self.kernel.docs.list("consensus_result", project_id=decision.project_id, limit=10**6)
            if c.get("decision_id") == decision_id or c.get("deliberation_id") in deliberation_ids
        ]
        dissent_rows = [
            d for d in self.kernel.docs.list("dissent_report", project_id=decision.project_id, limit=10**6)
            if d.get("deliberation_id") in deliberation_ids
        ]
        response_rows = [
            r for r in self.kernel.docs.list("perspective_response", project_id=decision.project_id, limit=10**6)
            if r.get("deliberation_id") in deliberation_ids
        ]
        retrospect_rows = [
            r for r in self.kernel.docs.list("retrospect", project_id=decision.project_id, limit=10**6)
            if r.get("decision_id") == decision_id
        ]
        result_dict = result.to_dict() if result else None
        # F15.1：每个分数都带上「这个数字意味着什么」，避免被读成正确概率
        if result_dict:
            for row in result_dict.get("score_rows") or []:
                row["support_meaning"] = describe_support(
                    row.get("total_score", 0.0),
                    data_basis=(
                        f"基于 {len(result_dict.get('evidence_refs') or [])} 条证据、"
                        f"{len(decision.constraints)} 条约束与当前权重"
                    ),
                    assumptions=[c.statement for c in decision.constraints if c.kind != "hard"][:5],
                    could_flip_if=[u.question for u in decision.unknowns][:5],
                )
        data = {
            "schema_version": "1.0",
            "kind": "decision_context_file",
            "project_id": decision.project_id,
            "decision": decision.to_dict(),
            "result": result_dict,
            "branches": [b.to_dict() for b in branches],
            "scenarios": [s.to_dict() for s in scenarios],
            "plans": [p.to_dict() for p in plans],
            "deliberations": [
                {
                    **d,
                    "consensus": next((c for c in consensus_rows
                                       if c.get("deliberation_id") == d.get("deliberation_id")), None),
                    "dissent": next((x for x in dissent_rows
                                     if x.get("deliberation_id") == d.get("deliberation_id")), None),
                    "responses": [r for r in response_rows
                                  if r.get("deliberation_id") == d.get("deliberation_id")],
                }
                for d in deliberations
            ],
            "retrospects": retrospect_rows,
            "audit_tail": self.kernel.audit.list(project_id=decision.project_id, limit=50),
        }
        # F25.4 / F33.2：免责声明与章节核对随档案一起走，导出即自带口径
        data["disclaimer"] = HALLUCINATION_DISCLAIMER
        data["archive_check"] = self._archive_check(decision, result, data)
        return data

    def export_json(self, decision_id: str) -> str:
        return json.dumps(self.build(decision_id), ensure_ascii=False, indent=2)

    def export_markdown(self, decision_id: str) -> str:
        data = self.build(decision_id)
        decision = data["decision"]
        result = data["result"]
        lines = [
            f"# 决策档案 {decision['decision_id']}",
            "",
            f"- 项目：{decision['project_id']}",
            f"- 问题：{decision['problem']}",
            f"- 状态：{decision['status']}（版本 v{decision['version']}）",
            f"- Schema：{data['schema_version']}",
            "",
            "## 目标",
        ]
        lines += [f"- {g['statement']}" for g in decision["goals"]] or ["- （无）"]
        lines.append("\n## 偏好权重")
        lines += [f"- {p['dimension']}: {p['weight']}（{p['direction']}，来源 {p['source']}）" for p in decision["preferences"]] or ["- （无）"]
        lines.append("\n## 约束")
        lines += [f"- [{'硬' if c['kind'] == 'hard' else '软'}] {c['statement']}" for c in decision["constraints"]] or ["- （无）"]
        lines.append("\n## 候选方案")
        lines += [f"- {o['name']}：{o['description']}" for o in decision["options"]] or ["- （无）"]
        lines.append("\n## 未知信息")
        lines += [f"- {u['question']}" for u in decision["unknowns"]] or ["- （无）"]
        if result:
            lines.append("\n## 评分结果")
            for row in result["score_rows"]:
                mark = "（已淘汰）" if row["eliminated"] else ""
                lines.append(f"- {row['option_name']}：{row['total_score']}{mark}")
            if result["recommended_option_id"]:
                name = next(
                    (r["option_name"] for r in result["score_rows"] if r["option_id"] == result["recommended_option_id"]),
                    result["recommended_option_id"],
                )
                lines.append(f"\n**推荐：{name}**")
            lines.append("\n### 推荐原因")
            lines += [f"- {r}" for r in result["reasons"]]
            lines.append("\n### 风险与未知")
            lines += [f"- {r}" for r in result["risks"]] or ["- （无）"]
            if result.get("third_option"):
                third = result["third_option"]
                lines.append("\n### 第三方案")
                lines.append(
                    f"- {third['name']}（{third['kind']}）\n"
                    f"  - 来源：{third['source_option_ids']}\n"
                    f"  - 代价：{third['cost']}\n"
                    f"  - 适用条件：{third['applicable_when']}\n"
                    f"  - 失效条件：{third['fails_when']}"
                )
        lines.append("\n## 深入审议")
        if not data.get("deliberations"):
            lines.append("- （无）")
        for item in data["deliberations"]:
            lines.append(f"- 审议 {item.get('deliberation_id')}（{item.get('status')}）")
            consensus = item.get("consensus") or {}
            if consensus:
                lines.append(
                    f"  - 综合推荐：{consensus.get('recommended_option_id') or '暂不推荐'}；"
                    f"共识度 {consensus.get('consensus_level')}"
                )
                # 共识要点与共同盲点也是正文：只写共识度会让"导出即完整"落空
                for agreement in consensus.get("agreements") or []:
                    lines.append(f"  - 共识：{agreement}")
                for disagreement in consensus.get("disagreements") or []:
                    lines.append(f"  - 分歧：{disagreement}")
                for blindspot in consensus.get("common_blindspots") or []:
                    lines.append(f"  - 共同盲点：{blindspot}")
                for opinion in consensus.get("minority_opinions") or []:
                    reasoning = _opinion_reasoning(opinion)
                    lines.append(f"  - 少数意见（{opinion.get('option_id')}）：{reasoning}")
            dissent = item.get("dissent") or {}
            for opinion in dissent.get("minority_opinions") or []:
                lines.append(f"  - 少数意见（{opinion.get('option_id')}）：{_opinion_reasoning(opinion)}")
            if dissent.get("notes"):
                lines.append(f"  - 保留说明：{dissent['notes']}")
            for response in item.get("responses") or []:
                if response.get("content"):
                    lines.append(f"  - {response.get('role')} 正文：{str(response.get('content'))[:500]}")
        lines.append("\n## 复盘")
        if not data.get("retrospects"):
            lines.append("- （无）")
        for retrospect in data.get("retrospects"):
            lines.append(f"- 实际结果：{retrospect.get('actual_result') or '（未记录）'}")
            if retrospect.get("actual_outcome"):
                lines.append(f"  - 实际结果概述：{retrospect['actual_outcome']}")
            for observation in retrospect.get("observations") or []:
                lines.append(f"  - 观察：{observation}")
            for lesson in retrospect.get("lessons") or []:
                lines.append(f"  - 教训：{lesson}")
            comparison = retrospect.get("comparison") or {}
            if comparison and comparison.get("verdict"):
                lines.append(f"  - 预期与实际比对：{comparison['verdict']}")
        lines.append("\n## 多次自决分支")
        for branch in data["branches"]:
            lines.append(f"- {branch['strategy']}：推荐 {branch['recommended_option_id']}")
        lines.append("\n## 情景推演")
        for scenario in data["scenarios"]:
            lines.append(f"- {scenario['name']}：{'推荐变化' if scenario['changed'] else '推荐不变'}；{scenario['delta_explanation']}")
        lines.append("\n## 执行计划")
        for plan in data["plans"]:
            lines.append(f"- {plan['title']}（{plan['status']}）")
            for task in plan["tasks"]:
                lines.append(f"  - [{task['status']}] {task['title']}")
        check = data.get("archive_check") or {}
        if check.get("empty"):
            lines.append("\n## 档案完整度提示")
            lines.append("- 以下章节当前没有内容（是档案本身没有，不是导出遗漏）：" + "、".join(check["empty"]))
        if check.get("unknown"):
            lines.append("- 以下章节无法从现有字段判断：" + "、".join(check["unknown"]))
        lines.append("\n---")
        lines.append("> 由 SDA 2.0.0 导出；分数为当前资料、权重与约束下的相对支持度，不是正确概率。")
        lines.append(f"> {data.get('disclaimer') or HALLUCINATION_DISCLAIMER}")
        return "\n".join(lines)

    def export_brief(self, decision_id: str) -> str:
        data = self.build(decision_id)
        decision = data["decision"]
        result = data["result"]
        recommended = "无可行方案"
        if result and result["recommended_option_id"]:
            recommended = next(
                (r["option_name"] for r in result["score_rows"] if r["option_id"] == result["recommended_option_id"]),
                result["recommended_option_id"],
            )
        return (
            f"决策 {decision['decision_id']}｜{decision['problem']}\n"
            f"推荐：{recommended}｜状态：{decision['status']}｜v{decision['version']}\n"
            f"方案 {len(decision['options'])} 个｜约束 {len(decision['constraints'])} 条｜未知 {len(decision['unknowns'])} 项"
        )

    # ---------- 导入 ----------

    def _allocate_decision_id(self, project_id: str) -> str:
        """为目标项目分配一个当前未被占用的新决策 ID。

        沿用 ``kernel.create_decision`` 的编号规则（D-{project}-{seq}），
        并从 business_id 唯一性出发循环避碰，保证导入副本不会撞上任何
        既有决策（包括其它租户/项目的实体）。
        """
        from senta.core.errors import NotFoundError
        from senta.core.ids import new_decision_id

        seq = self.kernel.docs.count("decision_context", project_id=project_id) + 1
        while True:
            candidate = new_decision_id(project_id, seq)
            try:
                self.kernel.docs.get_by_business_id("decision_context", candidate)
            except NotFoundError:
                return candidate
            seq += 1

    def import_json(self, project_id: str, payload: str | dict) -> dict:
        """导入决策档案为**目标项目下的一份全新副本**。

        安全修复（2026-11-07）：旧实现直接复用导出文件里的
        ``decision_id`` / ``internal_id`` / ``result_id``。由于存储层
        ``docs.save`` 是按 internal_id 的 upsert，且 ``(kind, business_id)``
        映射会被覆盖，把一个用户导出的档案导入另一用户的项目时，会用相同
        ID 覆盖原决策、把 ``project_id`` 改挂到导入方，导致原持有者 403、
        导入方却能用原 ID 读到他人数据。

        修法：导入一律重新分配决策、结果、版本副本与内部 ID，作为目标项目
        内的独立副本落库——绝不触碰任何既有实体。导出文件里的 ID 仅作为
        ``source_*`` 记入审计以便追溯，不参与写入。跨项目导入、以及
        「删除项目→再导入」的恢复语义都保持可用。
        """
        data = json.loads(payload) if isinstance(payload, str) else payload
        # 编号分配必须串行：_allocate_decision_id 是 count+避碰+save 的组合，
        # 两个并发导入会算出同一个 seq，后写覆盖先写（返回两个相同业务编号）。
        with _IMPORT_LOCK:
            return self._import_locked(project_id, data)

    def _import_locked(self, project_id: str, data: dict) -> dict:
        """``import_json`` 的落库段：调用方必须已持有 ``_IMPORT_LOCK``。"""
        from senta.core.ids import new_internal_id

        require_compatible(data.get("schema_version"))
        if data.get("kind") != "decision_context_file":
            raise ValidationError("不是 decision_context_file")
        if not isinstance(data.get("decision"), dict):
            raise ValidationError("决策档案缺少 decision 对象")
        from senta.domain.context import DecisionContext
        from senta.domain.decision_result import DecisionResult

        decision = DecisionContext.model_validate(data["decision"])
        source_decision_id = decision.decision_id
        source_result_id = (data.get("result") or {}).get("result_id")

        # 全部 ID 重新分配：decision_id / internal_id，以及派生版本副本 ID。
        decision.decision_id = self._allocate_decision_id(project_id)
        decision.internal_id = new_internal_id()
        decision.project_id = project_id

        # 跨项目导入不得沿用旧会话：会话属于原项目，保留会指向不存在的对象
        decision.conversation_id = None
        self.kernel.docs.save("decision_context", decision.decision_id, project_id, decision.to_dict())
        self.kernel._save_decision_version(decision)

        imported_result_id = None
        if data.get("result"):
            result = DecisionResult.model_validate(data["result"])
            # 结果必须指向新决策，且 result_id 与 internal_id 一并重新分配，
            # 否则 get_result() 按 {decision_id}-v{version}- 前缀会查不到，
            # 且原 result_id 可能覆盖他人结果。
            result.decision_id = decision.decision_id
            result.project_id = project_id
            result.result_id = f"{decision.decision_id}-v{decision.version}-imp-{new_internal_id()[:12]}"
            result.internal_id = new_internal_id()
            self.kernel.docs.save("decision_result", result.result_id, project_id, result.to_dict())
            imported_result_id = result.result_id

        # ---- 关联对象：分支 / 情景 / 计划 / 复盘 / 审议 ----
        # 只导决策与结果、丢掉已存在的分支与正文，会让"导入"看起来成功、
        # 实际档案残缺。这里按新决策重挂全部关联并重新分配 ID。
        from senta.domain.decision_result import DecisionBranch, Scenario
        from senta.domain.deliberation import ConsensusResult, Deliberation, DissentReport, PerspectiveResponse
        from senta.domain.execution import ExecutionPlan, Retrospect

        imported = {"branches": 0, "scenarios": 0, "plans": 0, "retrospects": 0, "deliberations": 0}
        skipped: list[str] = []
        plan_map: dict[str, str] = {}

        for index, raw in enumerate(data.get("plans") or []):
            try:
                plan = ExecutionPlan.model_validate(raw)
            except Exception as exc:
                skipped.append(f"plan: {type(exc).__name__}")
                continue
            new_plan_id = (f"PL-{decision.decision_id}" if index == 0
                           else f"PL-{decision.decision_id}-{index + 1}")
            old_task_ids = [task.task_id for task in plan.tasks]
            plan_map[plan.plan_id] = new_plan_id
            plan.plan_id = new_plan_id
            plan.decision_id = decision.decision_id
            plan.project_id = project_id
            plan.internal_id = new_internal_id()
            for task_index, task in enumerate(plan.tasks):
                task.plan_id = new_plan_id
                task.task_id = f"T{task_index + 1:02d}"
                task.internal_id = new_internal_id()
            for approval in plan.approvals:
                approval.plan_id = new_plan_id
                if approval.task_id in old_task_ids:
                    approval.task_id = f"T{old_task_ids.index(approval.task_id) + 1:02d}"
                approval.internal_id = new_internal_id()
            self.kernel.docs.save("execution_plan", new_plan_id, project_id, plan.to_dict())
            imported["plans"] += 1

        for index, raw in enumerate(data.get("branches") or []):
            try:
                branch = DecisionBranch.model_validate(raw)
            except Exception as exc:
                skipped.append(f"branch: {type(exc).__name__}")
                continue
            branch.decision_id = decision.decision_id
            branch.branch_id = f"{decision.decision_id}-B{index + 1:02d}"
            branch.internal_id = new_internal_id()
            self.kernel.docs.save("decision_branch", branch.branch_id, project_id, branch.to_dict())
            imported["branches"] += 1

        for index, raw in enumerate(data.get("scenarios") or []):
            try:
                scenario = Scenario.model_validate(raw)
            except Exception as exc:
                skipped.append(f"scenario: {type(exc).__name__}")
                continue
            scenario.decision_id = decision.decision_id
            scenario.scenario_id = f"{decision.decision_id}-S{index + 1:02d}-imp"
            scenario.internal_id = new_internal_id()
            self.kernel.docs.save("scenario", scenario.scenario_id, project_id, scenario.to_dict())
            imported["scenarios"] += 1

        for raw in data.get("retrospects") or []:
            try:
                retrospect = Retrospect.model_validate(raw)
            except Exception as exc:
                skipped.append(f"retrospect: {type(exc).__name__}")
                continue
            retrospect.retrospect_id = f"RT-{decision.decision_id}-{new_internal_id()[:8]}"
            retrospect.decision_id = decision.decision_id
            retrospect.project_id = project_id
            if retrospect.plan_id:
                retrospect.plan_id = plan_map.get(retrospect.plan_id)
            retrospect.internal_id = new_internal_id()
            self.kernel.docs.save("retrospect", retrospect.retrospect_id, project_id, retrospect.to_dict())
            imported["retrospects"] += 1
            if retrospect.retrospect_id not in decision.retrospect_ids:
                decision.retrospect_ids.append(retrospect.retrospect_id)

        for index, raw in enumerate(data.get("deliberations") or []):
            try:
                deliberation = Deliberation.model_validate(
                    {k: v for k, v in raw.items() if k not in {"consensus", "dissent", "responses"}}
                )
            except Exception as exc:
                skipped.append(f"deliberation: {type(exc).__name__}")
                continue
            new_deliberation_id = f"DEL-{decision.decision_id}-{index + 1:02d}"
            deliberation.deliberation_id = new_deliberation_id
            deliberation.decision_id = decision.decision_id
            deliberation.project_id = project_id
            deliberation.internal_id = new_internal_id()
            deliberation.context_snapshot = deliberation.context_snapshot or {}
            self.kernel.docs.save("deliberation", new_deliberation_id, project_id, deliberation.to_dict())

            consensus = raw.get("consensus")
            if consensus:
                item = ConsensusResult.model_validate(consensus)
                item.consensus_id = f"CON-{new_deliberation_id}"
                item.deliberation_id = new_deliberation_id
                item.decision_id = decision.decision_id
                item.internal_id = new_internal_id()
                self.kernel.docs.save("consensus_result", item.consensus_id, project_id, item.to_dict())
            dissent = raw.get("dissent")
            if dissent:
                item = DissentReport.model_validate(dissent)
                item.dissent_id = f"DIS-{new_deliberation_id}"
                item.deliberation_id = new_deliberation_id
                item.internal_id = new_internal_id()
                self.kernel.docs.save("dissent_report", item.dissent_id, project_id, item.to_dict())
            for response_raw in raw.get("responses") or []:
                try:
                    response = PerspectiveResponse.model_validate(response_raw)
                except Exception:
                    continue
                response.deliberation_id = new_deliberation_id
                response.response_id = f"{new_deliberation_id}-R{response.round_number}-{new_internal_id()[:8]}"
                response.internal_id = new_internal_id()
                self.kernel.docs.save("perspective_response", response.response_id, project_id, response.to_dict())
            imported["deliberations"] += 1

        if decision.retrospect_ids:
            self.kernel.docs.save("decision_context", decision.decision_id, project_id, decision.to_dict())

        self.kernel.audit.record(
            "decision.imported", project_id=project_id,
            entity_id=decision.decision_id,
            payload={"source": "context_file", "source_decision_id": source_decision_id,
                     "source_result_id": source_result_id, "id_reassigned": True},
        )
        return {
            "decision_id": decision.decision_id,
            "result_id": imported_result_id,
            "project_id": project_id,
            "status": "imported",
            "source_decision_id": source_decision_id,
            "imported": imported,
            "skipped": skipped,
        }
