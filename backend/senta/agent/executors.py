"""执行计划生成与执行器（SDA-AGT-001/002）。

- PlanBuilder：决策结果 → ExecutionPlan（任务、负责人、依赖、停止条件）；
- 执行目标三类：人类 / 模拟执行器 / 外部 Agent（经连接器调用）。
"""

from __future__ import annotations

from typing import Any, Callable

from senta.domain.decision_result import DecisionResult
from senta.domain.execution import ExecutionPlan, OwnerKind, PlanTask
from senta.kernel import SdaKernel


class PlanBuilder:
    def __init__(self, kernel: SdaKernel) -> None:
        self.kernel = kernel

    def build_from_result(
        self,
        decision_id: str,
        result: DecisionResult,
        title: str = "",
        hardware_connector_id: str = "mock-hardware-bridge",
        include_hardware: bool = True,
    ) -> ExecutionPlan:
        context = self.kernel.get_decision(decision_id)
        recommended_name = next(
            (r.option_name for r in result.score_rows if r.option_id == result.recommended_option_id),
            result.recommended_option_id or "无",
        )
        tasks: list[dict] = [
            {
                "title": f"向相关方说明推荐：{recommended_name}",
                "description": "依据：" + "；".join(result.reasons[:3]),
                "owner_kind": OwnerKind.HUMAN.value,
                "risk_level": "low",
                "input_payload": {"reasons": result.reasons},
            },
            {
                "title": "处理风险与未知项",
                "description": "；".join(result.risks[:5]) or "无显著风险记录",
                "owner_kind": OwnerKind.HUMAN.value,
                "risk_level": "medium",
                "depends_on": ["T01"],
                "input_payload": {"risks": result.risks, "unknowns": result.unknown_ids},
            },
            {
                "title": f"按推荐方案 {recommended_name} 执行落地",
                "description": "用户已确认后执行；高风险步骤需审批。",
                "owner_kind": OwnerKind.HUMAN.value,
                "risk_level": "medium",
                "depends_on": ["T02"],
                "input_payload": {"recommended": result.recommended_option_id},
            },
            {
                "title": "执行后复盘并回写决策记录",
                "description": "对比预期与实际，更新评估集。",
                "owner_kind": OwnerKind.HUMAN.value,
                "risk_level": "low",
                "depends_on": ["T03"],
                "input_payload": {"decision_id": decision_id},
            },
        ]
        if include_hardware and result.recommended_option_id:
            tasks.append(
                {
                    "title": "同步硬件状态输出（推荐指针/闸门）",
                    "owner_kind": OwnerKind.CONNECTOR.value,
                    "owner_id": hardware_connector_id,
                    "risk_level": "medium",
                    "depends_on": ["T01"],
                    "input_payload": {
                        "action": "set_recommendation",
                        "option_id": result.recommended_option_id,
                        "option_name": recommended_name,
                    },
                }
            )
        stop_conditions = [
            f"出现阻断性未知信息时停止（当前 {len(context.unknowns)} 项）",
            "预算或时间超出已确认约束时停止并重新决策",
            "用户撤销确认时停止",
        ]
        plan = self.kernel.create_plan(
            decision_id, title or f"{recommended_name} 落地计划", tasks, stop_conditions
        )
        return plan


class HumanExecutor:
    """人类执行器：任务交给人，系统只记录待办与回执。"""

    def __init__(self, assignee: str = "unassigned") -> None:
        self.assignee = assignee

    def __call__(self, payload: dict) -> dict:
        return {"assignee": self.assignee, "status": "pending_human", "payload": payload}


class MockExecutor:
    """模拟执行器：比赛/离线演示用，确定性完成并记录。"""

    def __init__(self, log: list[dict] | None = None) -> None:
        self.log = log if log is not None else []

    def __call__(self, payload: dict) -> dict:
        self.log.append({"executed": True, "payload": payload})
        return {"status": "succeeded", "mock": True, "payload": payload}


class ExternalAgentExecutor:
    """外部 Agent 执行器：经连接器调用，受权限/确认门约束。"""

    def __init__(self, invoker, connector_id: str) -> None:
        self.invoker = invoker
        self.connector_id = connector_id

    def __call__(self, payload: dict) -> dict:
        receipt = self.invoker.invoke(
            self.connector_id, payload, approved=True,
            idempotency_key=str(payload.get("idempotency_key", "")),
        )
        return receipt
