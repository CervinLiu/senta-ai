"""决策结果：DecisionResult、DecisionBranch（多次自决分支）、Scenario、ThirdOption。"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, Field

from senta.domain.base import SdaEntity


class BranchStrategy(str, Enum):
    BASELINE = "baseline"            # 当前权重
    WEIGHT_VARIANT = "weight_variant"  # 不同权重
    ADVERSARIAL = "adversarial"      # 反方审查
    RISK_FIRST = "risk_first"        # 风险优先
    COST_FIRST = "cost_first"        # 成本优先
    INSUFFICIENT_INFO = "insufficient_info"  # 资料不足情景


class ThirdOptionKind(str, Enum):
    COMBINE = "combine"          # 组合
    STAGE = "stage"              # 分阶段
    PILOT = "pilot"              # 试点后扩展
    GATHER_INFO = "gather_info"  # 先补资料再决定
    # F16.1：补齐三类——"都不选"和"做小一点"本来就是常见解法，不该缺席
    SCALE_DOWN = "scale_down"    # 缩小规模
    DEFER = "defer"              # 延期 / 等待信息
    DO_NOTHING = "do_nothing"    # 都不选 / 暂不行动


class ScoreRow(BaseModel):
    option_id: str
    option_name: str
    total_score: float
    dimension_scores: dict[str, float] = Field(default_factory=dict)
    eliminated: bool = False
    elimination_reason: str | None = None


class ThirdOption(SdaEntity):
    kind: ThirdOptionKind
    name: str
    description: str
    # 必须说明：来源（来自哪些方案）、代价、适用条件、失效条件
    source_option_ids: list[str] = Field(default_factory=list)
    cost: str = ""
    applicable_when: str = ""
    fails_when: str = ""
    resolves_conflict: str = ""
    # 追溯：由哪条规则/哪次审查生成。避免"这条第三方案哪来的"说不清。
    provenance: dict = Field(default_factory=dict)


class DecisionBranch(SdaEntity):
    branch_id: str
    decision_id: str
    strategy: BranchStrategy
    weights: dict[str, float] = Field(default_factory=dict)
    score_rows: list[ScoreRow] = Field(default_factory=list)
    recommended_option_id: str | None = None
    reasoning: str = ""
    adversarial_findings: list[str] = Field(default_factory=list)


class Scenario(SdaEntity):
    scenario_id: str
    decision_id: str
    name: str
    # 变量变化：{"budget_cap": 5000} 或 {"time_weeks": 2}
    changes: dict = Field(default_factory=dict)
    score_rows: list[ScoreRow] = Field(default_factory=list)
    recommended_option_id: str | None = None
    changed: bool = False
    delta_explanation: str = ""
    # F17.3：三情景（正常/乐观/困难）各自的失败备选与停止条件；
    # 非三情景推演时为空字典。
    kind: str = ""              # normal | optimistic | adverse | custom
    fallback: str = ""          # 该情景下推荐失效时的备选动作
    stop_if: str = ""           # 该情景下应停手的条件


class DecisionResult(SdaEntity):
    result_id: str
    decision_id: str
    project_id: str
    score_rows: list[ScoreRow] = Field(default_factory=list)
    recommended_option_id: str | None = None
    # 推荐原因、引用依据（evidence internal_id）、风险、未知
    reasons: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    unknown_ids: list[str] = Field(default_factory=list)
    third_option: ThirdOption | None = None
    pending_confirmations: list[str] = Field(default_factory=list)
    # 条件变化后的重算结果（保留基线以便对比）
    baseline_recommended_option_id: str | None = None
    engine_version: str = "1.0.0"
    reproducible_hash: str = ""
    # F14.2：每个备选都单独说理由，而不只说冠军为什么赢。
    option_rationales: dict[str, list[str]] = Field(default_factory=dict)
    # F15.3：未知一旦有答案，结论可能翻到哪里（先声明，不事后解释）
    unknown_flips: list[dict] = Field(default_factory=list)
    # F23.3：稳定性指标（分支一致率、情景稳健性、分差余量）
    stability: dict = Field(default_factory=dict)
    # F24.1/F24.3：第三方案遗漏审查 + 回环修正记录
    review: dict = Field(default_factory=dict)
    revisions: list[dict] = Field(default_factory=list)
    # F17.2：选后全链条推演（阶段/依赖/失败点/停止条件）
    rollout: dict = Field(default_factory=dict)
    # N05.1：可读编号（如 D-2026-0007），与内部 ID 并存，不改归属
    readable_id: str = ""
