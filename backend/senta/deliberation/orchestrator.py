"""多模型、多线程、多身份群体决策编排器（SDA-DEL-005）。

三轮审议：
  R1 隔离立场：每个视角 × 每个模型并行，只看到决策上下文；
  R2 互审：每个视角看到其他视角的结构化摘要，可改判须说明理由；
  R3 角色审查：反方/事实/约束/风险/用户利益五类独立审查者并行；
  综合：程序化统计（见 synthesis.py），不再调用模型投票。

并发与韧性：
  ThreadPoolExecutor 并行；future.result(timeout=assignment.timeout_seconds) 超时控制；
  单模型失败/超时只记该分支，其他分支继续；全部视角失败 → 规则引擎兜底降级；
  确定性 response_id 支持取消恢复与重复运行幂等；
  单模型失败绝不静默改路由（allow_fallback=False）——不得冒充其他模型的结果。
"""

from __future__ import annotations

import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError

from senta.core.clock import utc_now
from senta.core.errors import ModelUnavailableError, NotFoundError, ValidationError
from senta.deliberation.prompts import RESPONSE_SCHEMA, build_messages, validate_response
from senta.deliberation.synthesis import synthesize_consensus
from senta.identity import OutputNormalizer
from senta.domain.context import DecisionContext
from senta.domain.deliberation import (
    ConflictSet,
    ConsensusResult,
    Deliberation,
    DeliberationAuditEvent,
    DeliberationStatus,
    DissentReport,
    ModelAssignment,
    ModelRole,
    PerspectiveProfile,
    PerspectiveResponse,
    PerspectiveSource,
    ResponseStatus,
    RoundKind,
)

_KIND_DELIBERATION = "deliberation"
_KIND_RESPONSE = "perspective_response"
_KIND_PERSPECTIVE = "perspective_profile"
_KIND_CONSENSUS = "consensus_result"
_KIND_DISSENT = "dissent_report"
_KIND_CONFLICT = "conflict_set"
_KIND_AUDIT = "deliberation_audit_event"

_REVIEWER_ROLES = (
    ModelRole.REVIEWER_ADVERSARIAL,
    ModelRole.REVIEWER_FACTS,
    ModelRole.REVIEWER_CONSTRAINTS,
    ModelRole.REVIEWER_RISK,
    ModelRole.REVIEWER_USER_INTEREST,
)

# 系统默认合成视角（项目无任何视角档案时自动建立，可编辑可删除）
_SYSTEM_DEFAULT_PERSPECTIVES = (
    {"name": "稳健派", "description": "风险厌恶，重视成本与确定性",
     "variables": {"risk_tolerance": 0.3},
     "dimension_weights": {"cost": 0.5, "risk": 0.3, "value": 0.2}},
    {"name": "进取派", "description": "风险偏好，重视长期价值",
     "variables": {"risk_tolerance": 0.8},
     "dimension_weights": {"cost": 0.2, "risk": 0.1, "value": 0.7}},
    {"name": "平衡派", "description": "成本、风险、价值均衡考量",
     "variables": {"risk_tolerance": 0.5},
     "dimension_weights": {"cost": 0.34, "risk": 0.33, "value": 0.33}},
)


class DeliberationOrchestrator:
    """群体决策编排：视角档案 CRUD + 审议生命周期 + 综合 + 分歧报告。"""

    def __init__(self, kernel, gateway) -> None:
        self.kernel = kernel
        self.gateway = gateway
        self._cancel_events: dict[str, threading.Event] = {}

    # ================= 视角档案 =================

    def create_perspective(
        self,
        project_id: str,
        name: str,
        description: str = "",
        variables: dict | None = None,
        dimension_weights: dict | None = None,
        source: str = "user_selected",
    ) -> PerspectiveProfile:
        profile = PerspectiveProfile(
            perspective_id=f"PP-{secrets.token_hex(8)}",
            project_id=project_id,
            name=name,
            description=description,
            variables=variables or {},
            dimension_weights={k: float(v) for k, v in (dimension_weights or {}).items()},
            source=PerspectiveSource(str(source)),
            demographic_inference_used=False,
        )
        self.kernel.docs.save(_KIND_PERSPECTIVE, profile.perspective_id, project_id, profile.to_dict())
        self.kernel.audit.record("perspective.created", actor="user", project_id=project_id,
                                 entity_id=profile.perspective_id, payload={"name": name, "source": str(profile.source)})
        return profile

    def list_perspectives(self, project_id: str) -> list[PerspectiveProfile]:
        return [
            PerspectiveProfile.model_validate(d)
            for d in self.kernel.docs.list(_KIND_PERSPECTIVE, project_id=project_id, limit=10**6)
        ]

    def get_perspective(self, perspective_id: str) -> PerspectiveProfile:
        return PerspectiveProfile.model_validate(
            self.kernel.docs.get_by_business_id(_KIND_PERSPECTIVE, perspective_id)
        )

    def patch_perspective(self, perspective_id: str, **fields) -> PerspectiveProfile:
        profile = self.get_perspective(perspective_id)
        for key, value in fields.items():
            if key == "demographic_inference_used" and value:
                raise ValidationError("禁止开启人口统计推测：合成视角只承载显式声明的价值观变量")
            if key in ("perspective_id", "project_id", "is_synthetic"):
                raise ValidationError(f"字段不可修改: {key}")
            if hasattr(profile, key):
                setattr(profile, key, value)
        profile.touch()
        self.kernel.docs.save(_KIND_PERSPECTIVE, profile.perspective_id, profile.project_id, profile.to_dict())
        return profile

    def delete_perspective(self, perspective_id: str) -> None:
        profile = self.get_perspective(perspective_id)
        self.kernel.docs.delete(profile.internal_id)
        self.kernel.audit.record("perspective.deleted", actor="user", project_id=profile.project_id,
                                 entity_id=perspective_id)

    def _ensure_perspectives(self, project_id: str, perspective_ids: list[str] | None) -> list[PerspectiveProfile]:
        existing = {p.perspective_id: p for p in self.list_perspectives(project_id)}
        if perspective_ids:
            missing = [pid for pid in perspective_ids if pid not in existing]
            if missing:
                raise NotFoundError(f"视角档案不存在: {missing}")
            return [existing[pid] for pid in perspective_ids]
        if existing:
            return list(existing.values())
        # 无任何档案：建立系统默认合成视角（显式来源，可编辑可删除）
        created = []
        for spec in _SYSTEM_DEFAULT_PERSPECTIVES:
            profile = self.create_perspective(
                project_id, name=spec["name"], description=spec["description"],
                variables=spec["variables"], dimension_weights=spec["dimension_weights"],
                source="system_default",
            )
            created.append(profile)
        return created

    # ================= 审议生命周期 =================

    def create_deliberation(
        self,
        decision_id: str,
        perspective_ids: list[str] | None = None,
        assignments: list[dict] | None = None,
        title: str = "",
    ) -> Deliberation:
        context = self.kernel.get_decision(decision_id)
        perspectives = self._ensure_perspectives(context.project_id, perspective_ids)
        if not perspectives:
            raise ValidationError("没有可用的合成视角，请先创建视角档案")
        if assignments:
            plan = [ModelAssignment(**{**a, "assignment_id": a.get("assignment_id") or f"MA-{secrets.token_hex(8)}"})
                    for a in assignments]
        else:
            plan = self._default_assignments(perspectives)
        deliberation = Deliberation(
            deliberation_id=f"DL-{secrets.token_hex(8)}",
            decision_id=decision_id,
            project_id=context.project_id,
            title=title or f"群体决策审议：{context.problem[:40]}",
            assignments=plan,
            context_snapshot=context.to_dict(),
        )
        self.kernel.docs.save(_KIND_DELIBERATION, deliberation.deliberation_id,
                              deliberation.project_id, deliberation.to_dict())
        self.kernel.audit.record("deliberation.created", actor="user", project_id=deliberation.project_id,
                                 entity_id=deliberation.deliberation_id,
                                 payload={"decision_id": decision_id, "models": [a.adapter for a in plan],
                                          "perspectives": [p.perspective_id for p in perspectives]})
        return deliberation

    def _default_assignments(self, perspectives: list[PerspectiveProfile]) -> list[ModelAssignment]:
        pool = self._model_pool()
        plan: list[ModelAssignment] = []
        for index, profile in enumerate(perspectives):
            adapter = pool[index % len(pool)]
            plan.append(ModelAssignment(
                assignment_id=f"MA-{secrets.token_hex(8)}", role=ModelRole.PERSPECTIVE,
                adapter=adapter, model_ref=adapter, perspective_id=profile.perspective_id,
                capability="deep_reasoning", timeout_seconds=self._pool_timeout(adapter),
            ))
        for role in _REVIEWER_ROLES:
            adapter = pool[len(plan) % len(pool)]
            plan.append(ModelAssignment(
                assignment_id=f"MA-{secrets.token_hex(8)}", role=role,
                adapter=adapter, model_ref=adapter, perspective_id=None,
                capability="review" if role != ModelRole.REVIEWER_CONSTRAINTS else "deep_reasoning",
                timeout_seconds=self._pool_timeout(adapter),
            ))
        return plan

    def _model_pool(self) -> list[str]:
        """混合模型池（SDA-DEL-008）：真实适配器优先，人格 Mock 补齐。

        顺序：deliberation_pool 显式配置 > 全部非人格适配器 + 人格适配器 > mock。
        并行语义不变：单分支失败/超时只记该分支，绝不静默改路由冒充其他模型。
        """
        adapters = self.gateway.adapters
        configured = [
            name for name in getattr(self.gateway, "deliberation_pool", []) or []
            if name in adapters
        ]
        if configured:
            return configured
        real = sorted(name for name in adapters if not name.startswith(("persona_", "mock")))
        persona = sorted(name for name in adapters if name.startswith("persona_"))
        pool = real + persona
        return pool or ["mock"]

    @staticmethod
    def _pool_timeout(adapter: str) -> float:
        """真实适配器走网络给 60s；人格 Mock 本地确定性给 10s。"""
        return 10.0 if adapter.startswith("persona_") else 60.0

    def _persona_pool(self) -> list[str]:
        pool = sorted(name for name in self.gateway.adapters if name.startswith("persona_"))
        return pool or ["mock"]

    # ---------- 运行 ----------

    def run(self, deliberation_id: str, resume: bool = False) -> Deliberation:
        deliberation = self._load(deliberation_id)
        if str(deliberation.status) == DeliberationStatus.RUNNING.value:
            raise ValidationError("审议已在进行中，请先取消或等待完成")
        event = self._cancel_events.setdefault(deliberation_id, threading.Event())
        # 取消事件只在一次运行内有效：恢复运行必须清除，否则会立刻再次取消
        event.clear()
        responses = {r.response_id: r for r in self._load_responses(deliberation_id)}
        self._set_status(deliberation, DeliberationStatus.RUNNING)
        self._audit(deliberation, "deliberation.started" if not resume else "deliberation.resumed",
                    actor="user", payload={"resume": resume})

        rounds: list[dict] = []
        canceled = False
        round_number = 0
        try:
            for kind in deliberation.round_kinds:
                round_number += 1
                if event.is_set():
                    canceled = True
                    self._mark_round_canceled(deliberation, round_number, kind, responses)
                    break
                rounds.append(self._run_round(deliberation, round_number, kind, responses))
            if not canceled:
                self._synthesize_and_persist(deliberation, responses)
                self._finalize_status(deliberation, responses, canceled)
            else:
                self._set_status(deliberation, DeliberationStatus.CANCELED)
        except Exception as exc:  # 编排层异常：如实记录为失败，不吞错
            deliberation.error = str(exc)
            self._set_status(deliberation, DeliberationStatus.FAILED)
            self._audit(deliberation, "deliberation.failed", actor="system",
                        payload={"error": str(exc)})
            raise
        deliberation.rounds = rounds
        self._save(deliberation)
        return deliberation

    def _run_round(
        self,
        deliberation: Deliberation,
        round_number: int,
        kind: RoundKind,
        responses: dict[str, PerspectiveResponse],
    ) -> dict:
        started = utc_now().isoformat()
        self._audit(deliberation, "round.started", actor="system",
                    payload={"round": round_number, "kind": str(kind)}, round_number=round_number)
        tasks = self._round_tasks(deliberation, round_number, kind, responses)
        event = self._cancel_events[deliberation.deliberation_id]
        pending = []
        for response_id, assignment, payload in tasks:
            existing = responses.get(response_id)
            if existing is not None and str(existing.status) == ResponseStatus.SUCCEEDED.value:
                continue  # 幂等/恢复：已成功的响应不重复调用模型
            if event.is_set():
                self._store_response(responses, PerspectiveResponse(
                    response_id=response_id, deliberation_id=deliberation.deliberation_id,
                    round_number=round_number, role=assignment.role,
                    perspective_id=assignment.perspective_id, model_ref=assignment.model_ref,
                    adapter=assignment.adapter, status=ResponseStatus.CANCELED,
                    error="运行已取消，未执行", parsed={}), deliberation.project_id)
                continue
            pending.append((response_id, assignment, payload, existing))

        if pending:
            from contextvars import copy_context
            with ThreadPoolExecutor(max_workers=min(8, len(pending))) as pool:
                futures = {
                    pool.submit(copy_context().run, self._call_model, deliberation, round_number, assignment, payload, existing): response_id
                    for response_id, assignment, payload, existing in pending
                }
                for future, response_id in futures.items():
                    assignment = next(a for rid, a, _p, _e in pending if rid == response_id)
                    try:
                        # 超时控制：单个模型实例的超时只影响该分支
                        response = future.result(timeout=assignment.timeout_seconds + 1.0)
                    except FutureTimeoutError:
                        response = PerspectiveResponse(
                            response_id=response_id, deliberation_id=deliberation.deliberation_id,
                            round_number=round_number, role=assignment.role,
                            perspective_id=assignment.perspective_id, model_ref=assignment.model_ref,
                            adapter=assignment.adapter, status=ResponseStatus.TIMEOUT,
                            error=f"超过 {assignment.timeout_seconds}s 未返回（迟到结果已丢弃，调用已另行记录）",
                            parsed={})
                    except Exception as exc:  # 编排异常按失败记录，不波及其他分支
                        response = PerspectiveResponse(
                            response_id=response_id, deliberation_id=deliberation.deliberation_id,
                            round_number=round_number, role=assignment.role,
                            perspective_id=assignment.perspective_id, model_ref=assignment.model_ref,
                            adapter=assignment.adapter, status=ResponseStatus.FAILED,
                            error=str(exc), parsed={})
                    if event.is_set() and str(response.status) == ResponseStatus.SUCCEEDED.value:
                        response.error = (response.error or "") + "（运行期间被取消，结果仍如实记录）"
                    self._store_response(responses, response, deliberation.project_id)
        return {
            "round_number": round_number, "kind": str(kind), "isolated": round_number == 1,
            "started_at": started, "finished_at": utc_now().isoformat(),
            "response_ids": [rid for rid, _, _ in tasks],
        }

    def _mark_round_canceled(self, deliberation, round_number, kind, responses) -> None:
        for response_id, assignment, _payload in self._round_tasks(
                deliberation, round_number, kind, responses):
            existing = responses.get(response_id)
            if existing is None:
                self._store_response(responses, PerspectiveResponse(
                    response_id=response_id, deliberation_id=deliberation.deliberation_id,
                    round_number=round_number, role=assignment.role,
                    perspective_id=assignment.perspective_id, model_ref=assignment.model_ref,
                    adapter=assignment.adapter, status=ResponseStatus.CANCELED,
                    error="运行已取消，未执行", parsed={}), deliberation.project_id)

    def cancel(self, deliberation_id: str) -> Deliberation:
        deliberation = self._load(deliberation_id)
        event = self._cancel_events.setdefault(deliberation_id, threading.Event())
        event.set()
        if str(deliberation.status) == DeliberationStatus.RUNNING.value:
            self._audit(deliberation, "deliberation.cancel_requested", actor="user")
        return deliberation

    # ---------- 任务构造 ----------

    def _round_tasks(
        self,
        deliberation: Deliberation,
        round_number: int,
        kind: RoundKind,
        responses: dict[str, PerspectiveResponse],
    ) -> list[tuple[str, ModelAssignment, dict]]:
        context = DecisionContext.model_validate(deliberation.context_snapshot)
        options = [
            {"option_id": o.option_id, "name": o.name, "attributes": o.attributes,
             "source": str(o.source), "provenance": o.provenance}
            for o in context.options
        ]
        constraints = [c.to_dict() for c in context.constraints]
        facts = [f.to_dict() for f in context.facts]
        preferences = [p.to_dict() for p in context.preferences]
        unknowns = [u.question for u in context.unknowns]
        profiles = {p.perspective_id: p for p in self.list_perspectives(deliberation.project_id)}

        tasks: list[tuple[str, ModelAssignment, dict]] = []
        if round_number == 1:
            for assignment in deliberation.assignments:
                if str(assignment.role) != ModelRole.PERSPECTIVE.value:
                    continue
                profile = profiles.get(assignment.perspective_id or "")
                if profile is None:
                    continue
                payload = self._base_payload(deliberation, context, options, constraints,
                                             facts, preferences, unknowns, assignment)
                payload.update({
                    "round": 1, "role": ModelRole.PERSPECTIVE.value,
                    "persona": {"name": profile.name, "variables": profile.variables,
                                "dimension_weights": profile.dimension_weights},
                })
                tasks.append((self._response_id(deliberation, 1, assignment.perspective_id),
                              assignment, payload))
        elif round_number == 2:
            r1_by_perspective = {
                r.perspective_id: r for r in responses.values()
                if r.round_number == 1 and r.perspective_id and str(r.status) == ResponseStatus.SUCCEEDED.value
            }
            for assignment in deliberation.assignments:
                if str(assignment.role) != ModelRole.PERSPECTIVE.value:
                    continue
                own = r1_by_perspective.get(assignment.perspective_id or "")
                others = [
                    {"perspective_id": r.perspective_id,
                     "name": (profiles.get(r.perspective_id).name if profiles.get(r.perspective_id) else r.perspective_id),
                     "top_option_id": (r.parsed or {}).get("top_option_id"),
                     "scores": (r.parsed or {}).get("scores", {}),
                     "concerns": (r.parsed or {}).get("concerns", [])}
                    for pid, r in sorted(r1_by_perspective.items())
                    if pid != assignment.perspective_id
                ]
                payload = self._base_payload(deliberation, context, options, constraints,
                                             facts, preferences, unknowns, assignment)
                payload.update({
                    "round": 2, "role": ModelRole.PERSPECTIVE.value,
                    "persona": self._persona_of(profiles, assignment),
                    "others": others,
                    "own": {"top_option_id": (own.parsed or {}).get("top_option_id") if own else None,
                            "scores": (own.parsed or {}).get("scores", {}) if own else {}},
                })
                tasks.append((self._response_id(deliberation, 2, assignment.perspective_id),
                              assignment, payload))
        else:
            leader = self._leader_option(responses)
            reviewer_values = {r.value for r in _REVIEWER_ROLES}  # 枚举成员取 .value，勿用 str()
            for assignment in deliberation.assignments:
                if str(assignment.role) not in reviewer_values:
                    continue
                payload = self._base_payload(deliberation, context, options, constraints,
                                             facts, preferences, unknowns, assignment)
                payload.update({
                    "round": 3, "role": str(assignment.role), "leader_option_id": leader,
                })
                tasks.append((self._response_id(deliberation, 3, str(assignment.role)),
                              assignment, payload))
        return tasks

    def _base_payload(self, deliberation, context, options, constraints, facts,
                      preferences, unknowns, assignment) -> dict:
        return {
            "problem": context.problem,
            "options": options, "constraints": constraints, "facts": facts,
            "preferences": preferences, "unknowns": unknowns,
            "simulate": assignment.metadata.get("simulate"),
            "sleep_seconds": assignment.metadata.get("sleep_seconds", 5.0),
            "deliberation_id": deliberation.deliberation_id,
        }

    @staticmethod
    def _persona_of(profiles: dict, assignment: ModelAssignment) -> dict:
        profile = profiles.get(assignment.perspective_id or "")
        if profile is None:
            return {}
        return {"name": profile.name, "variables": profile.variables,
                "dimension_weights": profile.dimension_weights}

    @staticmethod
    def _response_id(deliberation: Deliberation, round_number: int, key: str | None) -> str:
        return f"{deliberation.deliberation_id}-R{round_number}-{key or 'none'}"

    @staticmethod
    def _leader_option(responses: dict[str, PerspectiveResponse]) -> str | None:
        counts: dict[str, int] = {}
        for response in responses.values():
            if response.round_number == 2 and str(response.status) == ResponseStatus.SUCCEEDED.value:
                top = (response.parsed or {}).get("top_option_id")
                if top:
                    counts[top] = counts.get(top, 0) + 1
        if not counts:
            for response in responses.values():
                if response.round_number == 1 and str(response.status) == ResponseStatus.SUCCEEDED.value:
                    top = (response.parsed or {}).get("top_option_id")
                    if top:
                        counts[top] = counts.get(top, 0) + 1
        if not counts:
            return None
        return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]

    # ---------- 模型调用 ----------

    def _call_model(
        self, deliberation: Deliberation, round_number: int,
        assignment: ModelAssignment, payload: dict,
        existing: PerspectiveResponse | None = None,
    ) -> PerspectiveResponse:
        response_id = self._response_id(deliberation, round_number,
                                        assignment.perspective_id if str(assignment.role) == ModelRole.PERSPECTIVE.value
                                        else str(assignment.role))
        started = time.monotonic()
        status, parsed, content, error = ResponseStatus.SUCCEEDED, {}, "", None
        actual_adapter = assignment.adapter
        actual_model = assignment.model_ref or assignment.adapter
        try:
            # Assignment metadata is the explicit per-branch delivery budget.  Do not
            # silently use a provider default (Kimi's reasoning default can be huge).
            max_tokens = assignment.metadata.get("max_tokens", 1800)
            if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens <= 0:
                raise ValidationError("审议 assignment.metadata.max_tokens 必须是正整数")
            reasoning_effort = assignment.metadata.get("reasoning_effort", "low")
            if reasoning_effort not in {"low", "high", "max"}:
                raise ValidationError("审议 reasoning_effort 必须为 low、high 或 max")
            # ModelCall records need project and tenant ownership.  This is deployment
            # identity only: no user identity is injected into global provider metadata.
            project = self.kernel.get_project(deliberation.project_id)
            parsed, model_response = self.gateway.chat(
                capability=assignment.capability,
                messages=build_messages(payload),
                json_schema=RESPONSE_SCHEMA,
                max_retries=0,
                max_tokens=max_tokens,
                adapter=assignment.adapter,
                allow_fallback=bool(getattr(self.gateway, "allow_ambiguous_text_fallback", False)),
                metadata={
                    "deliberation": payload,
                    "trace_id": deliberation.deliberation_id,
                    "project_id": deliberation.project_id,
                    "tenant_id": project.tenant_id,
                    "reasoning_effort": reasoning_effort,
                },
                prompt_template_version=assignment.prompt_template_version,
            )
            actual_adapter = model_response.adapter
            actual_model = model_response.model or model_response.adapter
            parsed = parsed or {}
            # 本地校验结构：坏响应如实记为失败分支，不进投票、不进综合
            schema_errors = validate_response(parsed)
            if schema_errors:
                status = ResponseStatus.FAILED
                error = "深审响应结构不合规：" + "；".join(schema_errors)
                parsed = {}
            content = model_response.content
        except ModelUnavailableError as exc:
            status, error = ResponseStatus.FAILED, str(exc)
        except Exception as exc:  # 其他异常同样只记本分支
            status, error = ResponseStatus.FAILED, f"{type(exc).__name__}: {exc}"
        response = PerspectiveResponse(
            response_id=response_id, deliberation_id=deliberation.deliberation_id,
            round_number=round_number, role=assignment.role,
            perspective_id=assignment.perspective_id,
            model_ref=actual_model,
            adapter=actual_adapter, status=status, parsed=parsed,
            content=content, error=error,
            latency_ms=int((time.monotonic() - started) * 1000),
        )
        if existing is not None:
            # 覆盖旧行（恢复/重试）：复用 internal_id 与 created_at，历史留痕在审计事件
            response.internal_id = existing.internal_id
            response.created_at = existing.created_at
        self._audit(deliberation, "response.recorded", actor=assignment.model_ref or assignment.adapter,
                    payload={"response_id": response_id, "round": round_number,
                             "role": str(assignment.role), "status": str(status),
                             "model_ref": response.model_ref},
                    round_number=round_number)
        return response

    # ---------- 综合与状态 ----------

    def _synthesize_and_persist(self, deliberation: Deliberation, responses: dict[str, PerspectiveResponse]) -> dict:
        profiles = {p.perspective_id: p for p in self.list_perspectives(deliberation.project_id)}
        result = synthesize_consensus(
            deliberation_id=deliberation.deliberation_id,
            decision_id=deliberation.decision_id,
            context_snapshot=deliberation.context_snapshot,
            responses=[r.to_dict() for r in responses.values()],
            perspectives={pid: p.to_dict() for pid, p in profiles.items()},
        )
        consensus = ConsensusResult(**result["consensus"])
        dissent = DissentReport(**result["dissent"])
        # A consensus may still contain valid rule-engine results, but it is never a
        # fully completed multi-model review when any recorded branch failed or timed
        # out. Keep the deterministic rule/constraint result authoritative.
        consensus.degraded = consensus.degraded or any(
            str(response.status) in (ResponseStatus.FAILED.value, ResponseStatus.TIMEOUT.value)
            for response in responses.values()
        )
        # 统一身份（SDA-IDN-001）：多模型协同如实披露，且不得冒充某个底层供应商
        models = sorted({
            r.adapter or r.model_ref for r in responses.values()
            if (r.adapter or r.model_ref)
        })
        if models:
            disclosure = OutputNormalizer().policy.multi_model_disclosure(models)
            if disclosure:
                stats = dict(consensus.statistics or {})
                stats["identity_disclosure"] = disclosure
                stats["model_chain"] = models
                consensus.statistics = stats
        self.kernel.docs.save(_KIND_CONSENSUS, consensus.consensus_id,
                              deliberation.project_id, consensus.to_dict())
        self.kernel.docs.save(_KIND_DISSENT, dissent.dissent_id,
                              deliberation.project_id, dissent.to_dict())
        for conflict in result["conflicts"]:
            entity = ConflictSet(**conflict)
            self.kernel.docs.save(_KIND_CONFLICT, entity.conflict_id,
                                  deliberation.project_id, entity.to_dict())
        self.kernel.audit.record(
            "deliberation.synthesized", actor="rule:engine", project_id=deliberation.project_id,
            entity_id=deliberation.deliberation_id,
            payload={"recommended": consensus.recommended_option_id,
                     "consensus_level": consensus.consensus_level,
                     "minority": len(consensus.minority_opinions),
                     "degraded": consensus.degraded})
        self._audit(deliberation, "deliberation.synthesized", actor="rule:engine",
                    payload={"recommended": consensus.recommended_option_id,
                             "consensus_level": consensus.consensus_level,
                             "minority": len(consensus.minority_opinions),
                             "degraded": consensus.degraded})
        return result

    def synthesize(self, deliberation_id: str) -> dict:
        deliberation = self._load(deliberation_id)
        responses = {r.response_id: r for r in self._load_responses(deliberation_id)}
        return self._synthesize_and_persist(deliberation, responses)

    def _finalize_status(self, deliberation: Deliberation, responses: dict[str, PerspectiveResponse], canceled: bool) -> None:
        if canceled:
            self._set_status(deliberation, DeliberationStatus.CANCELED)
            return
        all_responses = list(responses.values())
        r1 = [r for r in all_responses
              if r.round_number == 1 and str(r.role) == ModelRole.PERSPECTIVE.value]
        succeeded = [r for r in r1 if str(r.status) == ResponseStatus.SUCCEEDED.value]
        failed = [r for r in all_responses
                  if str(r.status) in (ResponseStatus.FAILED.value, ResponseStatus.TIMEOUT.value)]
        if not succeeded:
            # 全部视角失败/超时 → 规则引擎兜底（综合结果 degraded=True），
            # 决不能把空的深度分支标为 completed。
            self._set_status(deliberation, DeliberationStatus.DEGRADED)
            self._audit(deliberation, "deliberation.degraded", actor="rule:engine",
                        payload={"reason": "全部视角模型失败，规则引擎兜底"})
        elif failed:
            self._set_status(deliberation, DeliberationStatus.DEGRADED)
            self._audit(deliberation, "deliberation.degraded", actor="system",
                        payload={"reason": "至少一个审议分支失败或超时"})
        else:
            self._set_status(deliberation, DeliberationStatus.COMPLETED)

    def get_dissent(self, deliberation_id: str) -> DissentReport:
        return DissentReport.model_validate(
            self.kernel.docs.get_by_business_id(_KIND_DISSENT, f"DIS-{deliberation_id}")
        )

    def get_consensus(self, deliberation_id: str) -> ConsensusResult | None:
        try:
            return ConsensusResult.model_validate(
                self.kernel.docs.get_by_business_id(_KIND_CONSENSUS, f"CON-{deliberation_id}")
            )
        except NotFoundError:
            return None

    def get_deliberation(self, deliberation_id: str) -> Deliberation:
        return self._load(deliberation_id)

    def list_deliberations(self, decision_id: str | None = None,
                           project_id: str | None = None) -> list[Deliberation]:
        rows = self.kernel.docs.list(_KIND_DELIBERATION, project_id=project_id, limit=10**6)
        result = [Deliberation.model_validate(d) for d in rows]
        if decision_id:
            result = [d for d in result if d.decision_id == decision_id]
        return result

    def list_responses(self, deliberation_id: str) -> list[PerspectiveResponse]:
        return self._load_responses(deliberation_id)

    def list_audit_events(self, deliberation_id: str) -> list[DeliberationAuditEvent]:
        rows = self.kernel.docs.list(_KIND_AUDIT, limit=10**6,
                                     filters={"deliberation_id": deliberation_id})
        return [DeliberationAuditEvent.model_validate(d) for d in rows]

    # ---------- 内部 ----------

    def _load(self, deliberation_id: str) -> Deliberation:
        return Deliberation.model_validate(
            self.kernel.docs.get_by_business_id(_KIND_DELIBERATION, deliberation_id)
        )

    def _save(self, deliberation: Deliberation) -> None:
        deliberation.touch()
        self.kernel.docs.save(_KIND_DELIBERATION, deliberation.deliberation_id,
                              deliberation.project_id, deliberation.to_dict())

    def _set_status(self, deliberation: Deliberation, status: DeliberationStatus) -> None:
        deliberation.status = status
        self._save(deliberation)

    def _store_response(self, responses: dict[str, PerspectiveResponse],
                        response: PerspectiveResponse, project_id: str) -> None:
        responses[response.response_id] = response
        self.kernel.docs.save(_KIND_RESPONSE, response.response_id, project_id, response.to_dict())

    def _load_responses(self, deliberation_id: str) -> list[PerspectiveResponse]:
        rows = self.kernel.docs.list(_KIND_RESPONSE, limit=10**6,
                                     filters={"deliberation_id": deliberation_id})
        return [PerspectiveResponse.model_validate(d) for d in rows]

    def _audit(self, deliberation: Deliberation, event_type: str, actor: str = "system",
               payload: dict | None = None, round_number: int | None = None) -> None:
        event = DeliberationAuditEvent(
            event_id=f"DAE-{secrets.token_hex(8)}", deliberation_id=deliberation.deliberation_id,
            project_id=deliberation.project_id, round_number=round_number,
            event_type=event_type, actor=actor, payload=payload or {})
        self.kernel.docs.save(_KIND_AUDIT, event.event_id, deliberation.project_id, event.to_dict())
        self.kernel.audit.record(event_type, actor=actor, project_id=deliberation.project_id,
                                 entity_id=deliberation.deliberation_id, payload=payload or {})
