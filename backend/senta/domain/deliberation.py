"""多模型、多线程、多身份群体决策领域对象（SDA-DEL-001）。

设计边界（不可违反）：
- PerspectiveProfile 是**合成视角**，与 UserProfile（真实用户）严格区分；
- 禁止 DemographicInference（人口统计推测）——档案只承载显式声明的价值观变量；
- 少数意见不得静默删除（DissentReport.preserved 恒为 True，suppressed_count 恒为 0）；
- 硬约束淘汰优先于多数投票（冲突记入 ConflictSet，不覆盖）；
- 全部响应可审计（DeliberationAuditEvent + kernel.audit 双轨）。
"""

from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import Field

from senta.domain.base import SdaEntity


class PerspectiveSource(str, Enum):
    USER_SELECTED = "user_selected"     # 用户显式选择/配置
    SYSTEM_DEFAULT = "system_default"   # 系统内置默认视角
    IMPORTED = "imported"               # 从外部导入（可编辑可删除）


class ModelRole(str, Enum):
    """模型在审议中的角色。PERSPECTIVE 绑定一个合成视角；其余为独立审查者。"""

    PERSPECTIVE = "perspective"
    REVIEWER_ADVERSARIAL = "reviewer_adversarial"      # 反方：专门反对领先方案
    REVIEWER_FACTS = "reviewer_facts"                  # 事实：核对事实性陈述
    REVIEWER_CONSTRAINTS = "reviewer_constraints"      # 约束：核对硬约束满足
    REVIEWER_RISK = "reviewer_risk"                    # 风险：独立风险评估
    REVIEWER_USER_INTEREST = "reviewer_user_interest"  # 用户利益：代表真实用户利益
    SYNTHESIZER = "synthesizer"                        # 综合（程序化执行，不投票）


class DeliberationStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    DEGRADED = "degraded"      # 部分失败/超时，仍有有效结果
    FAILED = "failed"
    CANCELED = "canceled"


class RoundKind(str, Enum):
    ISOLATED_OPINION = "isolated_opinion"  # 第一轮：相互隔离，只看到决策上下文
    CROSS_REVIEW = "cross_review"          # 第二轮：互审，看到其他视角结构化摘要
    ROLE_REVIEW = "role_review"            # 第三轮：反方/事实/约束/风险/用户利益独立审查


class ResponseStatus(str, Enum):
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMEOUT = "timeout"
    CANCELED = "canceled"


class ConflictKind(str, Enum):
    VOTE_VS_CONSTRAINT = "vote_vs_constraint"  # 多数投票与硬约束淘汰冲突
    PREFERENCE_CONFLICT = "preference_conflict"  # 视角间偏好权重冲突
    FACT_DISPUTE = "fact_dispute"                # 事实性陈述争议
    SCORE_TIE = "score_tie"                      # 得分并列（需确定性决胜）


class PerspectiveProfile(SdaEntity):
    """合成视角档案：显式价值观变量 + 维度权重。

    不是真实用户画像：无姓名、无人群属性、无人口统计推测。
    """

    perspective_id: str
    project_id: str
    name: str
    description: str = ""
    # 显式声明的价值观变量，如 {"risk_tolerance": 0.7, "time_horizon": "long"}
    variables: dict[str, Any] = Field(default_factory=dict)
    # 维度权重（归一化前原始值），如 {"cost": 0.5, "value": 0.3, "risk": 0.2}
    dimension_weights: dict[str, float] = Field(default_factory=dict)
    source: PerspectiveSource = PerspectiveSource.USER_SELECTED
    # 安全边界标记：恒为合成视角；demographic_inference_used 恒为 False
    is_synthetic: bool = True
    demographic_inference_used: bool = False
    created_by: str = "user"


class ModelAssignment(SdaEntity):
    """一次审议中单个模型实例的分工：角色 + 适配器 + 超时。"""

    assignment_id: str
    role: ModelRole
    adapter: str = "mock"            # 适配器名（多模型：mock / persona-* / openai_compat）
    model_ref: str = ""              # 具体模型标识（审计用）
    perspective_id: str | None = None  # 仅 PERSPECTIVE 角色绑定
    capability: str = "deep_reasoning"
    timeout_seconds: float = 30.0
    prompt_template_version: str = "1.0"
    # 备注/故障注入（测试用）：{"simulate": "fail"|"timeout", "sleep_seconds": 5.0}
    metadata: dict = Field(default_factory=dict)


class Deliberation(SdaEntity):
    """一场群体决策：多视角 × 多模型 × 三轮审议。"""

    deliberation_id: str
    decision_id: str
    project_id: str
    title: str = ""
    status: DeliberationStatus = DeliberationStatus.PENDING
    assignments: list[ModelAssignment] = Field(default_factory=list)
    rounds: list[dict] = Field(default_factory=list)  # DeliberationRound 摘要（内部存储）
    round_kinds: list[RoundKind] = Field(
        default_factory=lambda: [RoundKind.ISOLATED_OPINION, RoundKind.CROSS_REVIEW, RoundKind.ROLE_REVIEW]
    )
    context_snapshot: dict = Field(default_factory=dict)  # 审议时点的决策上下文快照
    error: str | None = None


class DeliberationRound(SdaEntity):
    """一轮审议的执行记录。"""

    round_id: str
    deliberation_id: str
    round_number: int
    kind: RoundKind
    status: ResponseStatus = ResponseStatus.SUCCEEDED
    response_ids: list[str] = Field(default_factory=list)
    isolated: bool = True  # 第一轮隔离：响应互不暴露
    started_at: str | None = None
    finished_at: str | None = None


class PerspectiveResponse(SdaEntity):
    """单个模型实例在一轮中的输出（含失败/超时记录，不得删除）。"""

    response_id: str                     # 确定性 ID：{deliberation_id}-R{round}-{key}
    deliberation_id: str
    round_number: int
    role: ModelRole
    perspective_id: str | None = None
    model_ref: str = ""
    adapter: str = ""
    status: ResponseStatus = ResponseStatus.SUCCEEDED
    # 结构化立场：{"stance": "support|oppose|abstain", "scores": {...},
    #              "top_option_id": ..., "reasoning": [...], "concerns": [...]}
    parsed: dict = Field(default_factory=dict)
    content: str = ""
    error: str | None = None
    latency_ms: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


class ConflictSet(SdaEntity):
    """审议中发现的冲突集（记录而非静默覆盖）。"""

    conflict_id: str
    deliberation_id: str
    kind: ConflictKind
    members: list[str] = Field(default_factory=list)   # option_id / response_id / perspective_id
    description: str = ""
    resolution: str = ""                                # 程序化处置说明
    resolved_by: str = "rule:engine"                    # 处置者（规则引擎或用户）


class DissentReport(SdaEntity):
    """少数意见报告。preserved 恒为 True；suppressed_count 恒为 0。"""

    dissent_id: str
    deliberation_id: str
    minority_opinions: list[dict] = Field(default_factory=list)
    # 少数意见条目：{"perspective_id", "option_id", "reasoning", "round", "model_ref"}
    preserved: bool = True
    suppressed_count: int = 0
    notes: str = ""


class ConsensusResult(SdaEntity):
    """程序化综合结果：共识度、分歧、少数意见、共同盲点、条件敏感性。"""

    consensus_id: str
    deliberation_id: str
    decision_id: str
    consensus_level: float = 0.0        # 0~1，一致视角占比
    vote_counts: dict[str, int] = Field(default_factory=dict)   # option_id -> 票数
    agreements: list[str] = Field(default_factory=list)
    disagreements: list[str] = Field(default_factory=list)
    minority_opinions: list[dict] = Field(default_factory=list)
    common_blindspots: list[str] = Field(default_factory=list)  # 全部视角共同未覆盖的点
    conditional_sensitivities: list[dict] = Field(default_factory=list)
    hard_constraint_conflicts: list[str] = Field(default_factory=list)
    eliminated_by_constraints: list[str] = Field(default_factory=list)
    missing_data_flags: list[dict] = Field(default_factory=list)  # 缺失 ≠ 违规，只标记
    recommended_option_id: str | None = None
    degraded: bool = False
    statistics: dict = Field(default_factory=dict)


class DeliberationAuditEvent(SdaEntity):
    """审议审计事件（与 kernel.audit 双轨，保证全程可审计）。"""

    event_id: str
    deliberation_id: str
    project_id: str
    round_number: int | None = None
    event_type: str = ""            # round_started/response_recorded/timeout/canceled/...
    actor: str = "system"           # model_ref / role / user / rule:engine
    payload: dict = Field(default_factory=dict)
