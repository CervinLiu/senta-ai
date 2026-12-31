"""F29.3 执行结果回写：连接器/执行器产出必须能回到证据、决策与复盘里。

为什么要回写
------------
执行完只留一条 receipt，等于"做了但没人知道结果"。真实需求是：
* 结果要能当作后续决策的**证据**（可溯源、可引用）；
* 决策上下文要能看到"这件事已经执行过了、结果如何"；
* 复盘要能直接拿这条结果当实际值。

回写规则
--------
* 一切回写都**新增**记录，绝不改写已有的决策结论与用户输入；
* 写进决策上下文的只作为 ``fact``，且必须带 ``source_ids`` 指向刚建好的证据；
* 执行失败同样回写（失败也是事实），但标记 ``status``，不当成功用。
"""

from __future__ import annotations

import json

from senta.domain.context import Fact, StatementKind


def _summary(receipt, task_id: str, title: str) -> dict:
    status = str(getattr(receipt.status, "value", receipt.status))
    return {
        "task_id": task_id,
        "title": title,
        "status": status,
        "execution_id": getattr(receipt, "execution_id", ""),
        "started_at": getattr(receipt, "started_at", None),
        "finished_at": getattr(receipt, "finished_at", None),
        "output": getattr(receipt, "output", {}) or {},
        "error": getattr(receipt, "error", None),
    }


def write_back(
    kernel,
    *,
    project_id: str,
    receipt,
    task_id: str,
    title: str = "",
    decision_id: str | None = None,
) -> dict:
    """把一次执行回执写成证据，并（可选）登记为决策事实。

    返回 ``{"evidence_id", "fact_id", "written_to"}``；任何一步失败都如实返回
    ``skipped`` 原因，不让"回写"变成静默的成功假象。
    """
    payload = _summary(receipt, task_id, title)
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    status = payload["status"]
    evidence = kernel.register_evidence(
        project_id=project_id,
        kind="text",
        raw=body,
        title=(title or f"执行结果 {task_id}")[:120],
        mime_type="application/json",
        extracted_text=json.dumps(payload, ensure_ascii=False)[:4000],
        classification="execution_result",
        extraction_meta={"source": "connector_writeback", "task_id": task_id, "status": status},
    )
    written = ["evidence"]
    fact_id = ""
    if decision_id:
        try:
            context = kernel.get_decision(decision_id)
            statement = (
                f"任务 {task_id}（{title or '未命名'}）执行结果为 {status}"
                + (f"，错误：{payload['error']}" if payload["error"] else "")
            )
            fact = Fact(
                fact_id=f"F-{decision_id}-X{len(context.facts) + 1:03d}",
                statement=statement[:300],
                kind=StatementKind.FACT,
                source_ids=[evidence.evidence_id],
                confidence=1.0 if status == "succeeded" else 0.5,
            )
            facts = list(context.facts) + [fact]
            kernel.update_decision_context(
                decision_id,
                {"facts": [f.model_dump(mode="json") for f in facts]},
                actor="connector:writeback",
            )
            fact_id = fact.fact_id
            written.append("decision_fact")
        except Exception as exc:  # 决策不存在/状态不允许：如实报告，不掩盖
            written.append(f"decision_fact_skipped:{type(exc).__name__}")
    kernel.audit.record(
        "execution.written_back", actor="connector:writeback", project_id=project_id,
        entity_id=evidence.evidence_id,
        payload={"task_id": task_id, "status": status, "written_to": written},
    )
    return {
        "evidence_id": evidence.evidence_id,
        "fact_id": fact_id,
        "status": status,
        "written_to": written,
        "note": "回写只新增记录；原有决策结论与用户输入未被改写。",
    }
