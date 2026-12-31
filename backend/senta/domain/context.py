"""决策上下文：DecisionContext 及其组成（Option/Goal/Preference/Constraint/Unknown/Fact）。

五类标记（SDA-GOV-001）：事实、偏好、假设、推断、未知。
"""

from __future__ import annotations

from enum import Enum

from pydantic import Field

from senta.core.hashing import stable_hash
from senta.domain.base import SdaEntity


class StatementKind(str, Enum):
    FACT = "fact"
    PREFERENCE = "preference"
    ASSUMPTION = "assumption"
    INFERENCE = "inference"
    UNKNOWN = "unknown"


class PreferenceKind(str, Enum):
    EXPLICIT = "explicit"      # 用户明确说出
    STABLE = "stable"          # 稳定倾向（多次一致）
    CURRENT = "current"        # 当前状态/情绪相关
    INFERRED = "inferred"      # AI 推测（必须可编辑可删除）
    UNKNOWN = "unknown"


class ConstraintKind(str, Enum):
    HARD = "hard"  # 硬约束：不满足即淘汰/标记
    SOFT = "soft"  # 软约束：进入权重评分


class DecisionContextStatus(str, Enum):
    DRAFT = "draft"
    UNDERSTOOD = "understood"      # 已提取，待用户确认
    CONFIRMED = "confirmed"        # 用户已确认理解
    EVALUATED = "evaluated"
    APPROVED = "approved"
    # 用户明确拒绝当前理解。与 draft 区别：draft 是"还没确认"，可以继续
    # 结构化编辑后直接评估；rejected 是"明确说不对"，未重新确认前不得出推荐。
    REJECTED = "rejected"
    EXECUTING = "executing"
    DONE = "done"
    ROLLED_BACK = "rolled_back"


class Option(SdaEntity):
    option_id: str
    name: str
    description: str = ""
    # 属性值：如 {"budget": 8000, "duration_weeks": 6}
    attributes: dict = Field(default_factory=dict)
    source: str = "user"  # user | model | imported | third_option_template
    # 第三方案必须说明来源、代价、适用条件和失效条件
    provenance: dict = Field(default_factory=dict)
    # F11.3：把方案说清楚的四项独立字段（不再全部塞进 attributes 或一句描述）。
    # 含义：这个方案到底做了什么；成本：钱/时间/机会成本；
    # 资源：需要谁、需要什么；风险：最坏会怎样。
    meaning: str = ""
    cost: str = ""
    resources: str = ""
    risk: str = ""

    def missing_fields(self) -> list[str]:
        """返回未填写的说明字段，供上层如实提示「这个方案还没说清」。"""
        return [
            name for name, value in (
                ("meaning", self.meaning), ("cost", self.cost),
                ("resources", self.resources), ("risk", self.risk),
            ) if not str(value or "").strip()
        ]


class Goal(SdaEntity):
    goal_id: str
    statement: str
    priority: int = 1
    measurable: str | None = None
    source: str = "user"


class Preference(SdaEntity):
    preference_id: str
    dimension: str  # 如 value / cost / risk / feasibility / time
    weight: float = 0.0
    direction: str = "max"  # max | min
    kind: PreferenceKind = PreferenceKind.EXPLICIT
    source: str = "user"
    confidence: float = 1.0
    editable: bool = True


class Constraint(SdaEntity):
    constraint_id: str
    kind: ConstraintKind
    statement: str
    # 可执行检查：{"attribute": "budget", "op": "<=", "value": 10000}
    check: dict | None = None
    source: str = "user"
    confidence: float = 1.0


class Unknown(SdaEntity):
    unknown_id: str
    question: str
    impact: str = ""       # 缺失会如何影响决策
    blocking: bool = False  # 是否阻断最终推荐
    # F15.3：这个未知一旦得到某种答案，结论会翻转到哪 —— 先把"可能翻转"说在前面，
    # 而不是等结论出来再解释。option_ids 为空表示影响所有候选。
    flip_condition: str = ""
    flip_to_option_ids: list[str] = Field(default_factory=list)


class Fact(SdaEntity):
    fact_id: str
    statement: str
    kind: StatementKind = StatementKind.FACT
    source_ids: list[str] = Field(default_factory=list)  # evidence internal_ids
    confidence: float = 1.0


class DecisionContext(SdaEntity):
    decision_id: str
    project_id: str
    problem: str
    status: DecisionContextStatus = DecisionContextStatus.DRAFT
    version: int = 1
    goals: list[Goal] = Field(default_factory=list)
    preferences: list[Preference] = Field(default_factory=list)
    constraints: list[Constraint] = Field(default_factory=list)
    options: list[Option] = Field(default_factory=list)
    unknowns: list[Unknown] = Field(default_factory=list)
    facts: list[Fact] = Field(default_factory=list)
    conversation_id: str | None = None
    # 版本历史：每次修改记录 diff（不可回写旧版本）
    version_log: list[dict] = Field(default_factory=list)
    # 复盘关联（SDA-AGT-003）：执行后复盘 ID 列表，只追加不修改
    retrospect_ids: list[str] = Field(default_factory=list)
    # N05.1：可读编号（如 D-2026-0007）与自定义别名；internal_id / decision_id 不变。
    readable_id: str = ""
    custom_label: str = ""
    # N06.1：当前处于九段链的哪一段（由编排层推进，只前不后）
    chain_stage: str = "understand"
    chain_completed: list[str] = Field(default_factory=list)

    @classmethod
    def create(cls, project_id: str, problem: str, decision_id: str, **kwargs) -> "DecisionContext":
        return cls(decision_id=decision_id, project_id=project_id, problem=problem, **kwargs)

    def content_hash(self) -> str:
        """内容哈希：只覆盖"决策内容"，不覆盖展示名与流程进度。

        可读编号（N05.1）与九段链进度（N06.1）是给人看的位置标记，
        把它们算进哈希会让"同一份内容重算两次得到不同结果"，破坏可复现性。
        """
        data = self.model_dump(mode="json")
        for key in ("internal_id", "created_at", "updated_at",
                    "readable_id", "custom_label", "chain_stage", "chain_completed"):
            data.pop(key, None)
        return stable_hash(data)
