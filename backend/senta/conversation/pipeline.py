"""会话管线：自然聊天 → 结构化上下文 → 澄清 → 确认门（SDA-CONV-001/002）。

感性层负责理解与表达，理性层负责结构化事实；两层分离，情绪不改写事实。
未经用户确认，提取结果只以"候选"形式存在，不进入正式决策计算。
"""

from __future__ import annotations

from senta.conversation.extraction import Extractor, items_to_context_objects, rule_extract
from senta.conversation.profile import ProfileExtractor, ProfileService, default_user_id
from senta.conversation.schemas import ChatReply, ExtractionResult
from senta.core.hashing import stable_hash
from senta.domain.conversation import ResponseChannel
from senta.identity import OutputNormalizer
from senta.kernel import SdaKernel


class ConversationPipeline:
    def __init__(
        self,
        kernel: SdaKernel,
        extractor: Extractor | None = None,
        profile_service: ProfileService | None = None,
        normalizer: OutputNormalizer | None = None,
    ) -> None:
        self.kernel = kernel
        self.extractor = extractor or Extractor()
        self.profile_service = profile_service
        # 统一身份（SDA-IDN-001）：对外输出一律以 Senta 身份呈现
        self.normalizer = normalizer or OutputNormalizer()

    # ---------- 主入口 ----------

    def handle_message(
        self,
        conversation_id: str,
        text: str,
        use_model: bool = True,
    ) -> ChatReply:
        conversation = self.kernel.get_conversation(conversation_id)
        user_message = self.kernel.add_message(conversation_id, "user", text)

        # 1. 理解：提取结构化候选
        result, source = self.extractor.extract(text, use_model=use_model)

        # 1b. 画像候选：保守抽取用户自述偏好/倾向/状态（待确认，可编辑/删除）
        profile_changes = self._extract_profile_candidates(
            conversation, user_message, text, use_model
        )

        # 2. 若会话已绑定决策 → 合并候选（未确认状态）
        decision_id = self._decision_for_conversation(conversation.project_id, conversation_id)
        context_changes: list[str] = []
        if decision_id:
            context_changes = self._merge_candidates(
                decision_id, result,
                source_prefix=f"conversation:{user_message.message_id}", source_text=text,
                evidence_ids=[str(a) for a in (user_message.attachments or []) if str(a)],
            )
        summary_change = self._auto_compress_if_due(conversation_id)
        if summary_change:
            context_changes.append(summary_change)

        # 3. 澄清与确认门
        clarifications = list(result.clarifications)
        pending: list[str] = []
        if result.items and not decision_id:
            pending.append("已提取到候选上下文，请确认理解是否准确")
        if decision_id:
            if result.items:
                pending.append("本轮候选已写入待确认区，确认前不会进入正式评估")
            decision = self.kernel.get_decision(decision_id)
            if len(decision.options) < 2:
                clarifications.append("至少需要两个候选方案才能开始比较。")
            if not decision.constraints:
                clarifications.append("请告知硬性限制（如预算上限）。")

        # 4. 双通道回复
        rational = self._compose_rational(
            result, source, decision_id, profile_count=len(profile_changes)
        )
        emotional = result.emotional_note or self._default_emotional(text)

        # 5. 统一身份（SDA-IDN-001）：冒充表述改写为 Senta 身份（改写留痕于审计）
        locale = "zh-CN"
        if isinstance(getattr(self.kernel, "config", None), dict):
            locale = self.kernel.config.get("i18n", {}).get("default_locale", "zh-CN")
        normalized = self.normalizer.normalize_payload(
            {"rational": rational, "emotional": emotional}, locale=locale,
        )
        rational = normalized["rational"]
        emotional = normalized["emotional"]

        reply = ChatReply(
            rational=rational,
            emotional=emotional,
            pending_confirmations=pending,
            clarifications=clarifications,
            context_changes=context_changes,
            profile_changes=profile_changes,
        )
        self.kernel.add_message(
            conversation_id, "assistant",
            content=reply.model_dump_json(),
            channel=ResponseChannel.RATIONAL.value,
            context_changes=context_changes,
            trace_id=user_message.trace_id,
            pending_clarifications=clarifications,
            confirmation_required=bool(pending),
        )
        if emotional:
            self.kernel.add_message(
                conversation_id, "assistant", content=emotional,
                channel=ResponseChannel.EMOTIONAL.value,
            )
        return reply

    # ---------- 确认门 ----------

    def confirm_understanding(self, decision_id: str, approved: bool, corrections: dict | None = None) -> dict:
        """用户确认/修正系统理解。确认前不得进入 evaluate。"""
        decision = self.kernel.get_decision(decision_id)
        if corrections:
            self.kernel.update_decision_context(decision_id, corrections, actor="user:confirm")
            decision = self.kernel.get_decision(decision_id)
        status = "confirmed" if approved else "rejected"
        self.kernel.set_decision_status(decision_id, "confirmed" if approved else "draft")
        return {
            "decision_id": decision_id,
            "status": status,
            "options": len(decision.options),
            "constraints": len(decision.constraints),
            "note": "确认后才可执行 evaluate" if approved else "已退回草稿，请修正后重新确认",
        }

    # ---------- 画像候选（SDA-CONV-003） ----------

    def _extract_profile_candidates(
        self, conversation, user_message, text: str, use_model: bool = True
    ) -> list[str]:
        """保守抽取画像候选并落库（AI 推测/用户自述分层，来源可溯，待用户确认）。

        未装配画像服务时静默跳过（演示/测试可按需关闭）；抽取异常不阻塞主对话流程。
        """
        if self.profile_service is None:
            return []
        try:
            extractor = ProfileExtractor(gateway=getattr(self.extractor, "gateway", None))
            items, _source = extractor.extract(text, use_model=use_model)
            if not items:
                return []
            created = self.profile_service.record_extracted(
                project_id=conversation.project_id,
                user_id=default_user_id(conversation.project_id),
                items=items,
                source_prefix=f"conversation:{user_message.message_id}",
            )
            return [f"profile:+{len(created)}"] if created else []
        except Exception:
            # 画像抽取失败不得影响对话主链路（失败留痕由审计/日志承担，不静默改数据）
            return []

    # ---------- 内部 ----------

    def _decision_for_conversation(self, project_id: str, conversation_id: str) -> str | None:
        for decision in self.kernel.list_decisions(project_id):
            if decision.conversation_id == conversation_id:
                return decision.decision_id
        return None

    def ensure_decision(self, project_id: str, conversation_id: str, problem: str) -> str:
        """会话尚无决策时创建（问题陈述由澄清获得）。"""
        decision_id = self._decision_for_conversation(project_id, conversation_id)
        if decision_id:
            return decision_id
        decision = self.kernel.create_decision(project_id, problem, conversation_id=conversation_id)
        return decision.decision_id

    def _merge_candidates(
        self, decision_id: str, result: ExtractionResult, *, source_prefix: str, source_text: str,
        evidence_ids: list[str] | None = None,
    ) -> list[str]:
        decision = self.kernel.get_decision(decision_id)
        objects = items_to_context_objects(result.items, source_prefix, source_text,
                                           evidence_ids=evidence_ids)
        changes: dict = {}
        context_changes: list[str] = []
        for field, new_items in objects.items():
            if not new_items:
                continue
            existing = list(getattr(decision, field))
            existing_ids = {self._item_id(item) for item in existing}
            existing_content = {self._item_content_hash(item) for item in existing}
            to_add = [
                item for item in new_items
                if self._item_id(item) not in existing_ids
                and self._item_content_hash(item) not in existing_content
            ]
            if to_add:
                changes[field] = existing + to_add
                context_changes.extend(f"{field}:+{len(to_add)}")
        if changes:
            self.kernel.update_decision_context(decision_id, changes, actor="extractor")
            # 只有聊天候选转换将状态置为 understood；明示 API 编辑仍是 draft，
            # 以兼容程序化、已确认数据录入工作流。
            self.kernel.set_decision_status(decision_id, "understood")
        return context_changes

    @staticmethod
    def _item_id(item) -> str | None:
        for attr in ("goal_id", "preference_id", "constraint_id", "unknown_id", "option_id", "fact_id"):
            value = getattr(item, attr, None)
            if value:
                return value
        return None

    @staticmethod
    def _item_content_hash(item) -> str:
        """跨消息按语义去重，移除 ID、时间与候选来源后保留不同事实。"""
        data = item.model_dump(mode="json")
        for key in ("internal_id", "created_at", "updated_at"):
            data.pop(key, None)
        for key in ("goal_id", "preference_id", "constraint_id", "unknown_id", "option_id", "fact_id"):
            data.pop(key, None)
        if isinstance(data.get("provenance"), dict):
            data["provenance"] = {
                key: value for key, value in data["provenance"].items()
                if key not in {"source_ids", "content_hash"}
            }
        if "source_ids" in data:
            data["source_ids"] = []
        return stable_hash(data)

    def _auto_compress_if_due(self, conversation_id: str) -> str | None:
        """每十个用户轮生成抽取式摘要；只折叠索引，原文和可展开接口永远保留。"""
        messages = self.kernel.list_messages(conversation_id)
        user_turns = sum(1 for message in messages if str(message.role) == "user")
        if user_turns == 0 or user_turns % 10:
            return None
        from senta.context import ContextManager

        result = ContextManager(self.kernel).compress_conversation(
            conversation_id, label=f"第 {user_turns} 个用户轮自动摘要",
        )
        return f"conversation:summary:{user_turns}:folded={result['folded']}"

    @staticmethod
    def _compose_rational(
        result: ExtractionResult, source: str, decision_id: str | None, profile_count: int = 0
    ) -> str:
        parts = []
        if result.problem:
            parts.append(f"理解到的问题：{result.problem}")
        by_kind: dict[str, list[str]] = {}
        for item in result.items:
            by_kind.setdefault(item.kind, []).append(item.statement)
        labels = {"goal": "目标", "preference": "偏好", "constraint": "约束",
                  "unknown": "未知", "option": "候选方案", "fact": "事实"}
        for kind, statements in by_kind.items():
            parts.append(f"{labels.get(kind, kind)}：" + "；".join(statements[:5]))
        if result.clarifications:
            parts.append("还需要确认：" + "；".join(result.clarifications))
        if decision_id:
            parts.append(f"候选已并入决策 {decision_id}（待你确认后才会用于计算）。")
        if profile_count:
            parts.append(f"记录到画像候选 {profile_count} 条（待你确认，可随时编辑或删除）。")
        parts.append(f"（提取来源：{source}；以上为候选，需你确认）")
        return "\n".join(parts)

    @staticmethod
    def _default_emotional(text: str) -> str:
        if rule_extract(text).emotional_note:
            return rule_extract(text).emotional_note
        return ""
