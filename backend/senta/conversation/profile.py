"""用户画像服务：五类分层 + 来源/置信度/编辑/软删除/营销授权门禁（SDA-CONV-003）。

不变量：
- 画像项只描述真实用户，与合成视角 PerspectiveProfile 严格区分（D-019）；画像不得反喂合成人格。
- marketing_use_allowed 默认 False；置真必须走专用授权动作并留审计；创建/修补直接置真一律拒绝。
- AI_INFERENCE / UNKNOWN 项不得授权营销使用：推测与未知不是可营销的事实，须先经用户确认升级。
- 删除为软删除（deleted=True），可恢复；审计事件保留全部历史，不得静默删除。
- confidence ∈ [0,1]：反映提取/记录可靠度，不代表用户陈述的明确程度。
- 项目隔离：画像项按 project_id 落库（存储层过滤），导出/删除/备份随项目隔离（SDA-DATA-002）。
- 用户体系：SDA 1.0 无账户体系（APP-002 未来），项目即租户；默认用户为项目派生 ID
  （default_user_id）；API 可显式指定 user_id，为 App 登录预留。

规则提取保守：全部带来源与置信度，一句只归一层，否定句跳过，重复陈述去重。
"""

from __future__ import annotations

import re

from senta.core.errors import ValidationError
from senta.domain.user import ProfileItemKind, UserProfileItem
from senta.kernel import SdaKernel

KIND_LABELS: dict[str, str] = {
    ProfileItemKind.EXPLICIT_PREFERENCE.value: "明确偏好",
    ProfileItemKind.STABLE_TENDENCY.value: "稳定倾向",
    ProfileItemKind.CURRENT_STATE.value: "当前状态",
    ProfileItemKind.AI_INFERENCE.value: "AI 推测",
    ProfileItemKind.UNKNOWN.value: "未知",
}

# 可经 PATCH 修改的字段（身份/删除/营销授权不走本通道）
_UPDATABLE_FIELDS = ("statement", "kind", "confidence", "source", "editable", "confirmed")
# 不得授权营销使用的层：推测与未知不是可营销的事实
_NO_MARKETING_KINDS = (ProfileItemKind.AI_INFERENCE.value, ProfileItemKind.UNKNOWN.value)


def default_user_id(project_id: str) -> str:
    """项目派生默认用户（SDA 1.0 无账户体系，项目即租户）。"""
    return f"U-{project_id}"


# ---------- 保守规则提取（离线可用，全部为候选） ----------

_PREFERENCE_RE = re.compile(r"我(?:非常|很|特别|比较|更|越来越)?(?:喜欢|偏爱|偏好|看重|重视|倾向)")
_TENDENCY_RE = re.compile(r"我(?:通常|一般|习惯|总是|向来|平时|多数情况下)")
_STATE_RE = re.compile(r"我(?:现在|目前|当前|现阶段|最近)")
_UNKNOWN_RE = re.compile(r"我(?:还)?(?:没想好|不确定|不清楚|尚未确定)")
_NEGATION_CHARS = "不没无别莫"
_SENTENCE_SPLIT_RE = re.compile(r"[。；！!？?\n]")
_NORMALIZE_RE = re.compile(r"[\s，。；！？、,.;!?~～…]+")

# 顺序即优先级：未知 > 明确偏好 > 稳定倾向 > 当前状态；一句只归一层
_RULE_PATTERNS: tuple[tuple[str, re.Pattern[str], float], ...] = (
    (ProfileItemKind.UNKNOWN.value, _UNKNOWN_RE, 0.5),
    (ProfileItemKind.EXPLICIT_PREFERENCE.value, _PREFERENCE_RE, 0.7),
    (ProfileItemKind.STABLE_TENDENCY.value, _TENDENCY_RE, 0.65),
    (ProfileItemKind.CURRENT_STATE.value, _STATE_RE, 0.6),
)


def normalize_statement(statement: str) -> str:
    return _NORMALIZE_RE.sub("", statement or "")


def extract_profile_items(text: str, max_items: int = 3) -> list[dict]:
    """无模型的保守规则提取：只收录用户自述（我……），一句一层，否定跳过。"""
    items: list[dict] = []
    for sentence in _SENTENCE_SPLIT_RE.split(text or ""):
        sentence = sentence.strip()
        if not sentence:
            continue
        for kind, pattern, confidence in _RULE_PATTERNS:
            match = pattern.search(sentence)
            if match is None:
                continue
            if match.start() > 0 and sentence[match.start() - 1] in _NEGATION_CHARS:
                break  # 否定句（我不喜欢/还没）不当偏好收录
            items.append({"kind": kind, "statement": sentence[:80], "confidence": confidence})
            break
        if len(items) >= max_items:
            break
    return items


class ProfileExtractor:
    """模型优先、规则兜底的画像提取器（与 conversation.extraction.Extractor 同构）。"""

    def __init__(self, gateway=None) -> None:
        self.gateway = gateway

    def extract(self, text: str, use_model: bool = True) -> tuple[list[dict], str]:
        """返回 (items, 来源: model | rule)。items 为 {kind,statement,confidence} 字典列表。"""
        if use_model and self.gateway is not None:
            from senta.conversation.schemas import ProfileExtractionResult

            parsed, _response = self.gateway.chat(
                capability="structured_extract",
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "你是用户画像提取器。只输出 JSON：{items:[{kind,statement,confidence}]}。"
                            "kind 五选一：explicit_preference（用户明确说出的偏好）/"
                            "stable_tendency（用户自述的稳定习惯）/current_state（用户当前状态）/"
                            "ai_inference（你推测但用户未明说）/unknown（用户自述不确定）。"
                            "保守：拿不准就不提取；推测项 confidence 不高于 0.6；"
                            "不得提取与使用场景无关的隐私细节。"
                        ),
                    },
                    {"role": "user", "content": text},
                ],
                json_schema=ProfileExtractionResult.model_json_schema(),
                validator=ProfileExtractionResult,
                max_retries=1,
                degrade_to=lambda: {"items": extract_profile_items(text)},
            )
            if parsed:
                try:
                    result = ProfileExtractionResult.model_validate(parsed)
                    return [item.model_dump(mode="json") for item in result.items], "model"
                except Exception:
                    pass
        return extract_profile_items(text), "rule"


class ProfileService:
    """用户画像服务：画像项生命周期 + 治理门禁。只经 kernel.docs/kernel.audit 访问存储。"""

    KIND = "user_profile_item"

    def __init__(self, kernel: SdaKernel) -> None:
        self.kernel = kernel

    # ================= 创建 =================

    def add_item(
        self,
        *,
        project_id: str,
        user_id: str,
        kind: str,
        statement: str,
        source: str = "",
        confidence: float = 0.5,
        editable: bool = True,
        marketing_use_allowed: bool = False,
        confirmed: bool = False,
        actor: str = "user",
    ) -> UserProfileItem:
        if not project_id:
            raise ValidationError("画像项必须归属项目（project_id 不可为空）")
        if not user_id:
            raise ValidationError("画像项必须归属用户（user_id 不可为空）")
        statement = (statement or "").strip()
        if not statement:
            raise ValidationError("画像陈述不可为空")
        kind_value = self._kind_value(kind)
        if marketing_use_allowed:
            # 创建不得直接开启营销授权：必须走专用授权动作（留审计）
            raise ValidationError(
                "创建画像项不得开启营销使用授权；如需授权请调用营销授权端点",
                details={"endpoint": "POST /v1/profile/items/{item_id}/marketing-authorization"},
            )
        if not 0.0 <= confidence <= 1.0:
            raise ValidationError("confidence 必须在 [0,1] 内", details={"confidence": confidence})
        seq = self.kernel.docs.count(self.KIND, filters={"user_id": user_id}) + 1
        item = UserProfileItem(
            item_id=f"UP-{user_id}-{seq:04d}",
            user_id=user_id,
            kind=kind_value,
            statement=statement,
            source=source,
            confidence=confidence,
            editable=editable,
            marketing_use_allowed=False,
            confirmed=bool(confirmed),
        )
        self._save(item, project_id)
        self._audit("profile.item_created", item, actor,
                    {"kind": kind_value, "confidence": confidence, "source": source,
                     "confirmed": bool(confirmed)},
                    project_id)
        return item

    # ================= 查询 =================

    def get_item(self, item_id: str) -> UserProfileItem:
        return self._load(item_id)

    def list_items(
        self,
        project_id: str,
        user_id: str | None = None,
        kind: str | None = None,
        include_deleted: bool = False,
    ) -> list[UserProfileItem]:
        filters: dict = {}
        if user_id:
            filters["user_id"] = user_id
        if kind:
            filters["kind"] = self._kind_value(kind)
        rows = self.kernel.docs.list(self.KIND, project_id=project_id, filters=filters, limit=10**6)
        items = [UserProfileItem.model_validate(r) for r in rows]
        if not include_deleted:
            items = [i for i in items if not i.deleted]
        return items

    def summarize(self, project_id: str, user_id: str | None = None) -> dict:
        items = self.list_items(project_id, user_id=user_id, include_deleted=True)
        active = [i for i in items if not i.deleted]
        by_kind = {label: 0 for label in KIND_LABELS.values()}
        for item in active:
            by_kind[KIND_LABELS.get(str(item.kind), str(item.kind))] += 1
        return {
            "user_id": user_id,
            "total": len(active),
            "deleted": len(items) - len(active),
            "by_kind": by_kind,
            "marketing_authorized": sum(1 for i in active if i.marketing_use_allowed),
            "pending_confirmation": sum(
                1 for i in active if str(i.kind) == ProfileItemKind.AI_INFERENCE.value
            ),
        }

    # ================= 修改 =================

    def update_item(self, item_id: str, changes: dict, actor: str = "user") -> UserProfileItem:
        item = self._load(item_id)
        changes = {k: v for k, v in (changes or {}).items() if not k.startswith("_")}
        unknown = sorted(set(changes) - set(_UPDATABLE_FIELDS) - {"marketing_use_allowed"})
        if unknown:
            raise ValidationError(f"画像项不支持修改字段: {unknown}", details={"fields": unknown})
        if not item.editable:
            raise ValidationError(
                "该画像项已锁定（editable=False），不予修改",
                details={"item_id": item_id},
            )
        if changes.get("marketing_use_allowed") is True:
            # 修补不得直接开启营销授权；撤销（False）允许
            raise ValidationError(
                "开启营销使用授权必须走专用授权端点（留审计）",
                details={"endpoint": "POST /v1/profile/items/{item_id}/marketing-authorization"},
            )
        kind_changed = None
        if "kind" in changes:
            kind_changed = {"from": str(item.kind), "to": self._kind_value(changes["kind"])}
        if "statement" in changes:
            statement = (changes["statement"] or "").strip()
            if not statement:
                raise ValidationError("画像陈述不可为空")
            changes["statement"] = statement
        if "confidence" in changes and not 0.0 <= float(changes["confidence"]) <= 1.0:
            raise ValidationError(
                "confidence 必须在 [0,1] 内", details={"confidence": changes["confidence"]}
            )
        for key, value in changes.items():
            if key == "marketing_use_allowed":
                continue  # 仅允许撤销，在审计后统一处理
            setattr(item, key, value)
        revoked = changes.get("marketing_use_allowed") is False and item.marketing_use_allowed
        if revoked:
            item.marketing_use_allowed = False
        item.touch()
        project_id = self._project_of(item_id)
        self._save(item, project_id)
        payload: dict = {"fields": sorted(changes)}
        if kind_changed:
            payload["kind"] = kind_changed
        if revoked:
            payload["marketing_revoked"] = True
        self._audit("profile.item_updated", item, actor, payload, project_id)
        if revoked:
            # 营销授权撤销是治理显著动作，独立留审计
            self._audit("profile.marketing_revoked", item, actor, {"allowed": False}, project_id)
        return item

    # ================= 删除与恢复（软删除） =================

    def delete_item(self, item_id: str, actor: str = "user") -> UserProfileItem:
        item = self._load(item_id)
        if item.deleted:
            return item
        item.deleted = True
        item.touch()
        project_id = self._project_of(item_id)
        self._save(item, project_id)
        self._audit("profile.item_deleted", item, actor, {}, project_id)
        return item

    def restore_item(self, item_id: str, actor: str = "user") -> UserProfileItem:
        item = self._load(item_id)
        if not item.deleted:
            return item
        item.deleted = False
        item.touch()
        project_id = self._project_of(item_id)
        self._save(item, project_id)
        self._audit("profile.item_restored", item, actor, {}, project_id)
        return item

    # ================= 营销使用授权门禁 =================

    def set_marketing_authorization(
        self, item_id: str, allowed: bool, actor: str = "user"
    ) -> UserProfileItem:
        item = self._load(item_id)
        if item.deleted:
            raise ValidationError("已删除的画像项不得授权营销使用", details={"item_id": item_id})
        if allowed and str(item.kind) in _NO_MARKETING_KINDS:
            raise ValidationError(
                "AI 推测与未知项不得授权营销使用；请先经用户确认升级为明确偏好",
                details={"item_id": item_id, "kind": str(item.kind)},
            )
        if allowed == item.marketing_use_allowed:
            return item
        item.marketing_use_allowed = bool(allowed)
        item.touch()
        project_id = self._project_of(item_id)
        self._save(item, project_id)
        self._audit(
            "profile.marketing_authorized" if allowed else "profile.marketing_revoked",
            item, actor, {"allowed": bool(allowed)}, project_id,
        )
        return item

    # ================= 提取入库 =================

    def record_extracted(
        self,
        *,
        project_id: str,
        user_id: str,
        items: list[dict],
        source_prefix: str = "",
        max_items: int = 3,
        actor: str = "system:extractor",
    ) -> list[UserProfileItem]:
        """把提取候选落为画像项：去重 + 上限 + 逐项审计。返回实际新建的项。"""
        existing = {
            normalize_statement(i.statement)
            for i in self.list_items(project_id, user_id=user_id, include_deleted=False)
        }
        created: list[UserProfileItem] = []
        for raw in items[:max_items]:
            statement = (raw.get("statement") or "").strip()
            if not statement or normalize_statement(statement) in existing:
                continue
            item = self.add_item(
                project_id=project_id,
                user_id=user_id,
                kind=raw.get("kind", ProfileItemKind.AI_INFERENCE.value),
                statement=statement,
                source=source_prefix,
                confidence=float(raw.get("confidence", 0.5)),
                actor=actor,
            )
            existing.add(normalize_statement(statement))
            created.append(item)
        return created

    # ================= 内部 =================

    def _load(self, item_id: str) -> UserProfileItem:
        return UserProfileItem.model_validate(
            self.kernel.docs.get_by_business_id(self.KIND, item_id)
        )

    def _project_of(self, item_id: str) -> str | None:
        """项目 ID 随文档落库（_save 注入 doc["project_id"]，与存储层列双写）；
        实体本身不冗余该项目字段，避免领域模型与存储耦合。"""
        row = self.kernel.docs.get_by_business_id(self.KIND, item_id)
        return row.get("project_id")

    def _save(self, item: UserProfileItem, project_id: str | None) -> None:
        doc = item.to_dict()
        # 项目 ID 双写：存储层列（隔离/导出/删除过滤）+ 文档本体（跨适配器可自描述）
        doc["project_id"] = project_id
        self.kernel.docs.save(self.KIND, item.item_id, project_id, doc)

    def _audit(
        self,
        action: str,
        item: UserProfileItem,
        actor: str,
        payload: dict,
        project_id: str | None,
    ) -> None:
        """画像治理事件随项目落审计链：项目导出/审计视图可按 project_id 回放（与审议编排一致）。"""
        self.kernel.audit.record(
            action, actor=actor, project_id=project_id, entity_type=self.KIND,
            entity_id=item.item_id, payload=payload,
        )

    @staticmethod
    def _kind_value(kind: str) -> str:
        try:
            return ProfileItemKind(kind).value
        except ValueError as exc:
            valid = [k.value for k in ProfileItemKind]
            raise ValidationError(f"未知画像层: {kind}", details={"valid": valid}) from exc
