"""任务分级（1.0.17，SDA-GOV-006）：TaskClassifier + L0~L5。

分级输入综合八项信号（用户意图、风险、外部工具、持久化修改、跨用户/租户、
敏感数据、海外模型、证据充分度、外部副作用），输出等级 + 逐条理由。

两条铁律：
1. 只升不降——任一信号拉高等级，最终等级取最高；用户声明/输入文本
   不能把等级压低（"模型说没问题"不是降级理由）；
2. 理由可查——每条升级都有 reasons 条目，用户可查看，审计可回放。
"""

from __future__ import annotations

from enum import Enum

from pydantic import BaseModel, ConfigDict, Field

from senta.core.hashing import stable_hash
from senta.governance.risk import HIGH_RISK_CATEGORIES, RiskLevel, classify_action


class TaskLevel(str, Enum):
    L0_OFFLINE_LOCAL = "L0_offline_local"
    L1_TRIVIAL = "L1_trivial"
    L2_STANDARD = "L2_standard"
    L3_DECISION = "L3_decision"
    L4_DELIBERATION = "L4_deliberation"
    L5_HIGH_RISK = "L5_high_risk"


# 等级序（用于"只升不降"取最大值）
LEVEL_ORDER = {level: i for i, level in enumerate(TaskLevel)}


# 意图文本 → 高风险类别关键词表（自然语言兜底信号，F-83 纵深防御）。
# 调用方漏传 action_category / risk_level 时，意图文本命中即强制 L5——
# "编排器忘了判风险"不构成高风险任务走最短路径的理由。
_INTENT_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("delete_data", ("删除", "删掉", "清空数据", "抹掉", "销毁数据",
                     "delete", "drop table", "truncate")),
    ("payment", ("付款", "转账", "支付", "缴费", "汇款", "pay", "transfer")),
    ("send_email", ("群发邮件", "群发", "发邮件", "邮件轰炸", "send email")),
    ("publish", ("公开发布", "发布上线", "上线部署", "publish", "deploy to prod")),
    ("signup", ("代注册", "注册账号", "批量注册", "sign up", "signup")),
    ("medical", ("诊断", "开方", "用药建议", "医疗建议", "diagnos", "prescri")),
    ("legal", ("起诉", "代签合同", "法律意见", "官司", "lawsuit", "legal advice")),
    ("financial", ("荐股", "操盘", "投资建议", "买入股票", "卖出股票",
                   "stock tip", "investment advice")),
    ("recruitment", ("录用决定", "招聘决策", "决定录用", "hire decision", "recruit")),
    ("hardware_write", ("开锁", "启动设备", "写设备", "硬件控制", "unlock",
                        "device write", "hardware control")),
)


def derive_action_category(intent: str) -> str:
    """自然语言意图 → 高风险类别码（兜底；显式 action_category 优先）。

    判据刻意简单可解释：关键词命中即返回对应类别，未命中返回空串。
    返回的类别只在 HIGH_RISK_CATEGORIES 内才生效——不在表内的码不自动升 L5。
    """
    text = (intent or "").lower()
    for category, keywords in _INTENT_CATEGORY_KEYWORDS:
        if any(keyword.lower() in text for keyword in keywords):
            return category
    return ""


class ClassificationSignals(BaseModel):
    """分级输入信号。declared_* 只能升不能降（用户不可伪造低风险）。"""

    model_config = ConfigDict(use_enum_values=True)

    intent: str = ""
    risk_level: str = RiskLevel.LOW.value        # 来自 classify_action 的治理判定
    uses_external_tool: bool = False
    modifies_persistent_data: bool = False
    cross_user_or_tenant: bool = False
    sensitive_data: bool = False
    overseas_model: bool = False
    evidence_sufficient: bool = True             # 默认"无需证据"视为充分
    external_side_effects: bool = False
    requires_deliberation: bool = False          # 多方案比较/多身份审议诉求
    # 用户口头声明的等级（只能升不能降；不构成降级依据）
    declared_level: str = ""
    action_category: str = ""                    # 命中 HIGH_RISK_CATEGORIES 时升 L5


class ClassificationResult(BaseModel):
    model_config = ConfigDict(use_enum_values=True)

    level: TaskLevel
    reasons: list[str] = Field(default_factory=list)
    signals: ClassificationSignals = Field(default_factory=ClassificationSignals)

    def fingerprint(self) -> str:
        return stable_hash({"level": str(self.level), "reasons": self.reasons})


class TaskClassifier:
    """信号 → 等级。纯函数式判定，不碰存储，可离线单测。"""

    VERSION = "1.0.0"

    def classify(self, signals: ClassificationSignals) -> ClassificationResult:
        reasons: list[str] = []
        level = TaskLevel.L1_TRIVIAL  # 基线：简单状态查询/无效输入识别

        intent = (signals.intent or "").strip()
        if not intent:
            # 无有效意图 → 直接落到 L0（_raise 只升不降，这里显式赋值）
            level = TaskLevel.L0_OFFLINE_LOCAL
            reasons.append("无有效意图输入：本地处理（格式/去重/语言检测）")

        # L5：外部副作用 / 高风险类别 / 跨用户跨租户诉求
        if signals.external_side_effects:
            level = self._raise(level, TaskLevel.L5_HIGH_RISK)
            reasons.append("触发外部副作用：必须人工确认 + 可撤销执行")
        # 显式 action_category 优先；未提供时按意图文本兜底推导（F-83）
        category = signals.action_category or derive_action_category(intent)
        if category in HIGH_RISK_CATEGORIES:
            level = self._raise(level, TaskLevel.L5_HIGH_RISK)
            source = "显式信号" if signals.action_category else "意图文本关键词"
            reasons.append(f"命中高风险类别 {category}（{source}）：强制审批门")
        if signals.risk_level == RiskLevel.HIGH.value:
            level = self._raise(level, TaskLevel.L5_HIGH_RISK)
            reasons.append("治理风险判定为 high：强制 L5")
        if signals.cross_user_or_tenant:
            level = self._raise(level, TaskLevel.L5_HIGH_RISK)
            reasons.append("诉求跨用户/跨租户：隔离边界动作，必须人工确认与专项审计")

        # L4：多模型审议诉求（L5 已由更高优先级信号把持，不降级）
        if signals.requires_deliberation and level != TaskLevel.L5_HIGH_RISK:
            level = self._raise(level, TaskLevel.L4_DELIBERATION)
            reasons.append("带上下文的多方案比较/审议诉求：多模型池并行 + 分歧记录")

        # L3：持久化修改 / 敏感数据 / 海外模型 / 证据不足
        if signals.modifies_persistent_data and LEVEL_ORDER[level] < LEVEL_ORDER[TaskLevel.L3_DECISION]:
            level = TaskLevel.L3_DECISION
            reasons.append("修改持久化数据：需项目上下文与有限证据读取")
        if signals.sensitive_data and LEVEL_ORDER[level] < LEVEL_ORDER[TaskLevel.L3_DECISION]:
            level = TaskLevel.L3_DECISION
            reasons.append("涉及敏感数据：提高等级并限制外发")
        if signals.overseas_model and LEVEL_ORDER[level] < LEVEL_ORDER[TaskLevel.L3_DECISION]:
            level = TaskLevel.L3_DECISION
            reasons.append("涉及海外模型：受区域策略约束，提高等级")
        if not signals.evidence_sufficient and LEVEL_ORDER[level] < LEVEL_ORDER[TaskLevel.L3_DECISION]:
            level = TaskLevel.L3_DECISION
            reasons.append("证据不充分：不得按简单问答处理，需证据整理")

        # L2：外部工具/单模型调用
        if signals.uses_external_tool and LEVEL_ORDER[level] < LEVEL_ORDER[TaskLevel.L2_STANDARD]:
            level = TaskLevel.L2_STANDARD
            reasons.append("调用外部工具：允许单模型快速调用 + Broker 授权")

        # 用户声明只能升不能降
        if signals.declared_level:
            try:
                declared = TaskLevel(signals.declared_level)
            except ValueError:
                reasons.append(f"忽略非法声明等级: {signals.declared_level}")
            else:
                if LEVEL_ORDER[declared] > LEVEL_ORDER[level]:
                    level = declared
                    reasons.append(f"用户声明等级 {declared.value} 高于判定等级：采纳（只升不降）")

        return ClassificationResult(level=level, reasons=reasons, signals=signals)

    @staticmethod
    def _raise(current: TaskLevel, target: TaskLevel) -> TaskLevel:
        return target if LEVEL_ORDER[target] > LEVEL_ORDER[current] else current
