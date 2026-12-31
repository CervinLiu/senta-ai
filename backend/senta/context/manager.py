"""ContextManager：检索、组装、压缩、折叠、恢复、回滚与 token 预算（SDA-CTX-003/004）。

压缩不是删除原文：摘要之外，被折叠消息与原文全部保留，可展开、可修正、可回滚。
每次组装记录 context_manifest，便于审计与复现。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from senta.context.retrieval import HybridRetriever, RetrievalResult, bigram_jaccard, bigrams
from senta.context.tokens import estimate_tokens, fits_budget
from senta.context.withdrawal import list_withdrawals, references, source_ids
from senta.core.hashing import stable_hash
from senta.core.errors import ValidationError
from senta.domain.conversation import Message, ResponseChannel
from senta.domain.context import StatementKind
from senta.kernel import SdaKernel


@dataclass
class AssembledContext:
    project_id: str
    query: str = ""
    sections: dict[str, str] = field(default_factory=dict)
    manifest: dict = field(default_factory=dict)
    total_tokens: int = 0

    def render(self) -> str:
        parts = []
        for name, content in self.sections.items():
            if content:
                parts.append(f"## {name}\n{content}")
        return "\n\n".join(parts)


class ContextManager:
    def __init__(self, kernel: SdaKernel, token_budget: int = 6000, top_k: int = 8,
                 retriever: HybridRetriever | None = None) -> None:
        self.kernel = kernel
        self.token_budget = token_budget
        self.top_k = top_k
        # 检索装配：默认混合（向量 + bigram）；无 embedder 时显式降级 bigram（D-045）
        self.retriever = retriever or HybridRetriever()
        self.last_retrieval_meta: dict = {}

    # ---------- 检索 ----------

    @staticmethod
    def _bigrams(text: str) -> set[str]:
        return bigrams(text)

    def retrieve(self, query: str, documents: list[tuple[str, str]], top_k: int | None = None) -> list[str]:
        """检索（默认向量 + bigram 混合；向量不可用显式降级）。documents: [(id, text)]。"""
        return self.retrieve_detailed(query, documents, top_k).ids

    def retrieve_detailed(self, query: str, documents: list[tuple[str, str]],
                          top_k: int | None = None, project_id: str = "") -> RetrievalResult:
        """带元信息的检索：模式（hybrid/bigram_fallback/empty）与权重记入 manifest。"""
        result = self.retriever.retrieve(
            query, documents, top_k or self.top_k, project_id=project_id,
        )
        self.last_retrieval_meta = dict(result.meta)
        return result

    # ---------- 组装 ----------

    def assemble(
        self,
        project_id: str,
        query: str = "",
        decision_id: str | None = None,
        conversation_id: str | None = None,
        token_budget: int | None = None,
    ) -> AssembledContext:
        budget = token_budget or self.token_budget
        candidates: list[tuple[str, str, int]] = []  # (section, content, priority)
        manifest_sources: list[dict] = []
        retrieval_meta: dict = {}
        withdrawals = list_withdrawals(self.kernel, project_id)
        withdrawn_ids = source_ids(withdrawals)
        if withdrawals:
            notice = "\n".join(f"资料 {row['evidence_id']} 已撤回；旧版本和旧对话仅为历史，"
                               "不得将原件或其摘要作为当前事实。相关信息须重新核对。"
                               for row in withdrawals)
            candidates.append(("资料撤回声明", notice, 0))

        # 1. 项目永久事实：只有已确认（及其后续执行态）决策中的 Fact 才能
        # 跨决策提升。候选/草稿不因被抽取而成为“项目事实”。
        confirmed_statuses = {"confirmed", "evaluated", "approved", "executing", "done"}
        confirmed_facts: list[str] = []
        unconfirmed_facts: list[str] = []
        for decision in self.kernel.list_decisions(project_id):
            for fact in decision.facts:
                if withdrawn_ids.intersection(fact.source_ids):
                    continue
                if getattr(fact.kind, "value", fact.kind) != StatementKind.FACT.value:
                    continue
                entry = f"[{decision.decision_id}] {fact.statement}"
                if str(decision.status) in confirmed_statuses:
                    confirmed_facts.append(entry)
                else:
                    unconfirmed_facts.append(entry)
        if confirmed_facts:
            candidates.append(("项目事实", "\n".join(confirmed_facts[:30]), 1))
        if unconfirmed_facts:
            candidates.append(("待确认事实候选（不可作为已确认事实）",
                               "\n".join(unconfirmed_facts[:30]), 3))

        # 2. 当前目标 / 已确认约束 / 未知
        if decision_id:
            decision = self.kernel.get_decision(decision_id)
            if decision.project_id != project_id:
                raise ValidationError("决策不属于当前项目")
            candidate_state = str(decision.status) not in confirmed_statuses
            prefix = "待确认" if candidate_state else "当前"
            if decision.goals:
                candidates.append((f"{prefix}目标", "\n".join(g.statement for g in decision.goals), 2))
            if decision.constraints:
                lines = [f"{'硬' if str(c.kind) == 'hard' else '软'}约束：{c.statement}" for c in decision.constraints]
                candidates.append((f"{prefix}约束", "\n".join(lines), 2))
            if decision.unknowns:
                candidates.append(("未知信息", "\n".join(u.question for u in decision.unknowns), 3))

        # 2.5 已确认画像：只有用户确认过、且项目开启画像使用时才进入背景。
        project = self.kernel.get_project(project_id)
        if project.metadata.get("profile_enabled", True):
            from senta.conversation.profile import KIND_LABELS

            rows = self.kernel.docs.list("user_profile_item", project_id=project_id, limit=10**6)
            usable = [
                row for row in rows
                if row.get("confirmed") and not row.get("deleted")
                and str(row.get("kind")) in {"explicit_preference", "stable_tendency", "current_state"}
            ]
            if usable:
                lines = [f"[{KIND_LABELS.get(str(row.get('kind')), str(row.get('kind')))}] {row.get('statement', '')}"
                         for row in usable]
                candidates.append(("已确认画像（用户许可，仅作偏好参考）", "\n".join(lines[:20]), 3))

        # 3. 相关证据片段（分块检索）
        # 只取开头 1500 字会让长材料的尾部永远检索不到；这里按窗口切块，
        # 命中哪块就引用哪块，并把"哪些内容没读"写进背景说明。
        evidences = self.kernel.list_evidence(project_id)
        if evidences:
            coverage: list[str] = []
            for evidence in evidences:
                meta = evidence.extraction_meta or {}
                if meta.get("truncated") or meta.get("degraded"):
                    coverage.append(
                        f"[{evidence.evidence_id}] {meta.get('degrade_reason') or '解析被降级'}；"
                        f"未覆盖范围：{meta.get('unread_scope') or '未说明'}"
                    )
            if coverage:
                candidates.append(("资料覆盖说明", "\n".join(coverage), 2))
        if evidences and query:
            chunks: list[tuple[str, str]] = []
            chunk_text: dict[str, str] = {}
            for evidence in evidences:
                body = evidence.extracted_text or ""
                if not body:
                    continue
                size, overlap = 1200, 200
                for index, start in enumerate(range(0, max(1, len(body)), size - overlap)):
                    piece = body[start:start + size]
                    if not piece.strip():
                        continue
                    chunk_id = f"{evidence.evidence_id}#c{index}"
                    chunks.append((chunk_id, piece))
                    chunk_text[chunk_id] = piece
            result = self.retrieve_detailed(query, chunks, project_id=project_id)
            retrieval_meta = dict(result.meta)
            snippets = []
            seen: set[str] = set()
            for chunk_id in result.ids:
                if chunk_id not in chunk_text:
                    continue
                evidence_id = chunk_id.split("#", 1)[0]
                if evidence_id in seen:
                    continue
                seen.add(evidence_id)
                snippets.append(f"[{evidence_id}] {chunk_text[chunk_id][:600]}")
                manifest_sources.append({"evidence_id": evidence_id, "why": "retrieval_hit",
                                         "chunk": chunk_id})
            if snippets:
                candidates.append(("相关证据", "\n---\n".join(snippets), 4))

        # 4. 最近必要对话（working 层，取最后若干条）
        if conversation_id:
            conversation = self.kernel.get_conversation(conversation_id)
            if conversation.project_id != project_id:
                raise ValidationError("会话不属于当前项目")
            # 取真正最新的消息：先按升序取前 200 条再取"最近 12 条"是旧缺陷，
            # 第 205 条的新限制会被永久漏掉。
            messages = self.kernel.list_messages(conversation_id, limit=200, latest=True)
            cutoff = max((row["withdrawn_at"] for row in withdrawals), default="")
            recent = [m for m in messages
                      if str(m.channel) == ResponseChannel.RATIONAL.value
                      and not references(m.attachments, withdrawn_ids)
                      and not references(m.content, withdrawn_ids)
                      # 旧助手回复可能无 source_ids，但包含原件的转述；保守不回灌。
                      and not (cutoff and str(m.role) == "assistant"
                               and m.created_at.isoformat() <= cutoff)][-12:]
            if recent:
                lines = [f"{m.role}: {m.content[:300]}" for m in recent]
                section = "最近对话（撤回前内容仅供历史，不是当前资料事实）" if withdrawals else "最近对话"
                candidates.append((section, "\n".join(lines), 5))

        # 5. 历史决策摘要
        decisions = self.kernel.list_decisions(project_id)
        if decisions:
            lines = []
            for decision in decisions:
                if any(impact["decision_id"] == decision.decision_id
                       for row in withdrawals for impact in row.get("affected_decisions", [])):
                    lines.append(f"{decision.decision_id}：历史依据含已撤回资料，旧推荐不代表当前结论，须重新核对。")
                result = self.kernel.get_result(decision.decision_id)
                if result and result.recommended_option_id:
                    name = next(
                        (r.option_name for r in result.score_rows if r.option_id == result.recommended_option_id),
                        result.recommended_option_id,
                    )
                    lines.append(f"{decision.decision_id} v{decision.version}：推荐 {name}")
            if lines:
                candidates.append(("历史决策摘要", "\n".join(lines), 6))

        # 6. 用户当前话语
        if query:
            candidates.append(("当前问题", query, 0))

        # 按优先级装预算
        candidates.sort(key=lambda item: item[2])
        ordered_texts = [(name, content) for name, content, _ in candidates]
        selected: dict[str, str] = {}
        remaining = budget
        for name, content in ordered_texts:
            cost = estimate_tokens(content)
            if cost <= remaining:
                selected[name] = content
                remaining -= cost
        total = budget - remaining

        manifest = {
            "project_id": project_id,
            "query": query,
            "decision_id": decision_id,
            "conversation_id": conversation_id,
            "token_budget": budget,
            "tokens_used": total,
            "sections": {name: estimate_tokens(content) for name, content in selected.items()},
            "sources": manifest_sources,
            "retrieval": retrieval_meta,
            "withdrawn_evidence_ids": [row["evidence_id"] for row in withdrawals],
            "manifest_hash": stable_hash({"sections": sorted(selected)}),
        }
        return AssembledContext(
            project_id=project_id, query=query, sections=selected,
            manifest=manifest, total_tokens=total,
        )

    # ---------- 压缩与折叠 ----------

    def compress_conversation(self, conversation_id: str, label: str = "") -> dict:
        """生成会话摘要并折叠旧消息。原文保留（core 原则 5），可展开。"""
        conversation = self.kernel.get_conversation(conversation_id)
        messages = self.kernel.list_messages(conversation_id)
        if not messages:
            return {"summary": "", "folded": 0}

        # 抽取式摘要：用户目标/约束/未知/方案相关语句
        key_lines: list[str] = []
        withdrawals = list_withdrawals(self.kernel, conversation.project_id)
        withdrawn_ids = source_ids(withdrawals)
        for message in messages:
            if str(message.role) != "user":
                continue
            if references(message.attachments, withdrawn_ids) or references(message.content, withdrawn_ids):
                continue
            for sentence in message.content.replace("。", "\n").split("\n"):
                sentence = sentence.strip("，；、 ")
                if any(k in sentence for k in ("预算", "目标", "约束", "方案", "必须", "不能", "不确定", "想")):
                    if sentence and sentence not in key_lines:
                        key_lines.append(sentence[:120])
        summary = (
            f"会话摘要（{label or conversation.title or conversation.conversation_id}）：\n"
            + "\n".join(f"- {line}" for line in key_lines[:20])
            + f"\n（共 {len(messages)} 条消息，原文保留，可展开）"
        )
        if withdrawals:
            summary += "\n【撤回声明】项目有已撤回资料；历史消息和摘要不得替代当前事实，相关依据须重新确认。"

        folded_ids = [m.internal_id for m in messages]
        for message in messages:
            if message.internal_id not in conversation.folded_message_ids:
                conversation.folded_message_ids.append(message.internal_id)
        conversation.summary_ref = f"summary:{conversation_id}"
        self.kernel.docs.save("conversation", conversation.conversation_id,
                              conversation.project_id, conversation.to_dict())
        # 摘要存为系统消息（不删原文）
        self.kernel.add_message(conversation_id, "system", summary, channel=ResponseChannel.SYSTEM.value)
        self.kernel.audit.record(
            "conversation.compressed", project_id=conversation.project_id,
            entity_id=conversation_id, payload={"folded": len(folded_ids), "summary_tokens": estimate_tokens(summary)},
        )
        return {"summary": summary, "folded": len(folded_ids), "conversation_id": conversation_id}

    def expand_conversation(self, conversation_id: str) -> list[Message]:
        """展开折叠会话：返回全部原文消息（含被折叠的）。"""
        return self.kernel.list_messages(conversation_id)

    # ---------- 快照与回滚 ----------

    def create_snapshot(self, project_id: str, label: str = "") -> dict:
        return self.kernel.create_snapshot(project_id, label)

    def restore_snapshot(self, snapshot_id: str) -> str:
        return self.kernel.restore_snapshot(snapshot_id)

    def rollback_decision(self, decision_id: str, target_version: int):
        return self.kernel.rollback_decision(decision_id, target_version)

    # ---------- 人工修正摘要 ----------

    def correct_summary(self, conversation_id: str, corrected_summary: str) -> dict:
        """错误摘要可人工修正、重建（原摘要消息保留，新增修正版）。"""
        self.kernel.add_message(
            conversation_id, "system",
            f"【人工修正摘要】{corrected_summary}",
            channel=ResponseChannel.SYSTEM.value,
        )
        return {"conversation_id": conversation_id, "corrected": True}
