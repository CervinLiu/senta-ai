"""决策 API：创建/上下文/理解确认/评估/模拟/自决/综合/确认/复盘。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from senta.api.deps import ensure_project_tenant, get_kernel, ok, require_api_key
from senta.core.errors import SDAError

router = APIRouter(dependencies=[Depends(require_api_key)])


def _ensure_decision_tenant(request: Request, kernel, decision_id: str) -> None:
    """决策归属链（D-080）：decision_context.project_id → project → 租户校验。"""
    decision = kernel.get_decision(decision_id)
    ensure_project_tenant(request, kernel.get_project(decision.project_id))


@router.post("/projects/{project_id}/decisions")
def create_decision(request: Request, project_id: str, body: dict):
    kernel = get_kernel(request)
    ensure_project_tenant(request, kernel.get_project(project_id))
    if body.get("conversation_id"):
        from senta.core.errors import PermissionDeniedError
        conversation = kernel.get_conversation(body["conversation_id"])
        if conversation.project_id != project_id:
            raise PermissionDeniedError("会话不属于当前项目")
    decision = kernel.create_decision(project_id, body.get("problem", ""),
                                      conversation_id=body.get("conversation_id"))
    return ok(decision.to_dict(), request)


@router.get("/decisions/{decision_id}")
def get_decision(request: Request, decision_id: str):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    result = kernel.get_result(decision_id)
    return ok({
        "context": kernel.get_decision(decision_id).to_dict(),
        "result": result.to_dict() if result else None,
    }, request)


@router.patch("/decisions/{decision_id}/context")
def patch_context(request: Request, decision_id: str, body: dict):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    from senta.core.errors import ValidationError
    from senta.decision.constraints import normalize_check
    current = kernel.get_decision(decision_id).to_dict()
    editable = {"problem", "goals", "preferences", "constraints", "options", "unknowns", "facts"}
    for key, value in body.items():
        if key.startswith("_") or key in editable:
            continue
        # Older clients send the whole context. Same-value read-only metadata may be
        # ignored, but an attempt to mutate it must never reach persistence.
        if key not in current or value != current[key]:
            raise ValidationError(f"背景字段不可直接修改: {key}")
    # 硬限制的结构化检查在这里就校验：格式错了要当场说清，而不是存进去
    # 让规则引擎当成"无法验证"甚至"已通过"。
    if isinstance(body.get("constraints"), list):
        for index, item in enumerate(body["constraints"]):
            if not isinstance(item, dict) or item.get("check") is None:
                continue
            normalized, error = normalize_check(item["check"])
            if error:
                raise ValidationError(
                    f"constraints[{index}].check 无效：{error}",
                    details={"field": f"constraints[{index}].check",
                             "allowed_ops": ["<=", ">=", "<", ">", "==", "!=", "in", "not_in", "contains"]},
                )
            item["check"] = normalized
    changes = {k: v for k, v in body.items() if k in editable}
    if not changes:
        return ok(current, request)
    decision = kernel.update_decision_context(decision_id, changes)
    # 主动结构化编辑视为重新表达，撤销"已拒绝"标记；只有用户自己的编辑会
    # 走到这里，后台写入不会替用户翻案。
    if str(decision.status) == "rejected":
        decision = kernel.set_decision_status(decision_id, "draft")
        kernel.audit.record("decision.reopened_by_edit", actor="user",
                            project_id=decision.project_id, entity_id=decision_id,
                            payload={"note": "用户直接编辑背景，重新进入待确认状态"})
    return ok(decision.to_dict(), request)


def _ensure_understanding_allows(decision) -> None:
    """拒绝理解后，未经重新确认不得出推荐（各评估入口共用）。"""
    if str(decision.status) == "rejected":
        raise SDAError(
            "用户已明确拒绝当前理解，未重新确认前不能评估或审议",
            details={"decision_id": decision.decision_id, "status": "rejected",
                     "next": "修改背景或重新确认理解后再试"},
        )


@router.post("/decisions/{decision_id}/understand")
def understand(request: Request, decision_id: str, body: dict):
    """提取并请求用户确认：approved=false 时只返回待确认项。"""
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    from senta.conversation import ConversationPipeline

    pipeline = ConversationPipeline(kernel)
    approved = bool(body.get("approved", False))
    result = pipeline.confirm_understanding(decision_id, approved=approved,
                                            corrections=body.get("corrections"))
    return ok(result, request)


@router.post("/decisions/{decision_id}/evaluate")
def evaluate(request: Request, decision_id: str):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    decision = kernel.get_decision(decision_id)
    _ensure_understanding_allows(decision)
    # 聊天抽取写入的 candidate 会把状态置为 understood；它们尚未获用户确认，
    # 不得进入正式规则评分。直接 API 结构化编辑仍可保留 draft 工作流兼容性。
    if str(decision.status) not in ("confirmed", "draft", "evaluated"):
        raise SDAError(f"决策状态不允许评估: {decision.status}")
    result = kernel.evaluate_decision(decision_id)
    return ok(result.to_dict(), request)


@router.post("/decisions/{decision_id}/simulate")
def simulate(request: Request, decision_id: str, body: dict):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    _ensure_understanding_allows(kernel.get_decision(decision_id))
    scenario, changed, explanation = kernel.simulate_decision(
        decision_id, body.get("name", "情景推演"), body.get("changes", {})
    )
    return ok({
        "scenario": scenario.to_dict(),
        "changed": changed,
        "explanation": explanation,
    }, request)


@router.post("/decisions/{decision_id}/self-decide")
def self_decide(request: Request, decision_id: str, body: dict | None = None):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    _ensure_understanding_allows(kernel.get_decision(decision_id))
    strategies = (body or {}).get("strategies")
    branches, recommended, reasons, divergences = kernel.self_decide(decision_id, strategies)
    return ok({
        "branches": [b.to_dict() for b in branches],
        "synthesized_recommendation": recommended,
        "synthesis_reasons": reasons,
        "divergences": divergences,
    }, request)


@router.post("/decisions/{decision_id}/synthesize")
def synthesize(request: Request, decision_id: str):
    """综合最近一次多次自决的分支结果。"""
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    from senta.decision.self_decide import synthesize as _synthesize
    from senta.domain.decision_result import DecisionBranch

    decision = kernel.get_decision(decision_id)
    branches = [
        DecisionBranch.model_validate(d)
        for d in kernel.docs.list("decision_branch", project_id=decision.project_id, limit=10**6)
        if d.get("decision_id") == decision_id
    ]
    _ensure_understanding_allows(decision)
    if not branches:
        raise SDAError("尚未运行多次自决，请先调用 /self-decide")
    recommended, reasons, divergences = _synthesize(branches)
    return ok({
        "synthesized_recommendation": recommended,
        "synthesis_reasons": reasons,
        "divergences": divergences,
    }, request)


@router.post("/decisions/{decision_id}/approve")
def approve(request: Request, decision_id: str, body: dict):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    approved = bool(body.get("approved", False))
    # 拒绝理解 → rejected（不是 draft）：draft 还能直接评估，rejected 必须先重新
    # 确认或由用户主动编辑背景，避免"拒绝了却仍然出推荐"。
    kernel.set_decision_status(decision_id, "approved" if approved else "rejected")
    kernel.audit.record(
        "decision.user_approved" if approved else "decision.user_rejected",
        actor="user", project_id=kernel.get_decision(decision_id).project_id,
        entity_id=decision_id, payload={"note": body.get("note", "")},
    )
    return ok({"decision_id": decision_id, "approved": approved}, request)


@router.post("/decisions/{decision_id}/review")
def review(request: Request, decision_id: str, body: dict):
    """决策复盘（SDA-AGT-003）：结构化落 retrospect 文档 + 审计，反哺评估集。"""
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    retrospect = kernel.create_retrospect(
        decision_id,
        plan_id=body.get("plan_id"),
        actual_outcome=body.get("outcome", ""),
        actual_result=body.get("actual_result", ""),
        observations=body.get("observations", []),
        metrics=body.get("metrics", {}),
        lessons=body.get("lessons", []),
        rating=body.get("rating"),
        created_by=body.get("created_by", "user"),
    )
    return ok(retrospect.to_dict(), request)


@router.get("/projects/{project_id}/decisions")
def list_project_decisions(request: Request, project_id: str):
    kernel = get_kernel(request)
    ensure_project_tenant(request, kernel.get_project(project_id))
    return ok([d.to_dict() for d in kernel.list_decisions(project_id)],
              request)


@router.get("/decisions/{decision_id}/versions")
def versions(request: Request, decision_id: str):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    return ok({"versions": kernel.list_decision_versions(decision_id)}, request)


@router.post("/decisions/{decision_id}/rollback")
def rollback(request: Request, decision_id: str, body: dict):
    kernel = get_kernel(request)
    _ensure_decision_tenant(request, kernel, decision_id)
    target = int(body.get("target_version", 1))
    decision = kernel.rollback_decision(decision_id, target)
    return ok(decision.to_dict(), request)
