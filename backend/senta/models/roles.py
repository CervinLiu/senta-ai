"""模型角色抽象与四级任务路由（2.0.0，模型体系定稿的接口层）。

依据《模型体系定稿》：Senta 不按「每个功能配一个大模型」组织，而是按**角色分工 +
任务分级**。本模块只定义"角色 / 分级 / 注册表"这一层契约，不改变任何现有真实
调用链、不采购也不安装任何模型、不发起网络请求、不隐藏 Mock 为真实模型。

设计原则
--------
1. **角色是命名接口，不是供应商**：RouterModel / TaskAnalyzerModel / VisionModel
   等都以 Protocol + 数据类描述「职责、输入、输出、需要的 Capability」，未来接
   DeepSeek / GLM / Qwen-VL / 豆包 ASR 时只做绑定，不改决策核心（F31.4 / F34.3）。
2. **四级路由 L0–L3 与现有六级 TaskLevel 并存**：现有 `isolation.classify.TaskLevel`
   (L0~L5) 是安全分级，已经上线且被大量测试覆盖，本模块**不替换它**，而是提供
   文档要求的 L0–L3 任务复杂度视图与安全分级的映射，供编排层按需选用。
3. **角色可以共享同一个实际模型**：前期 Router / TaskAnalyzer / Compression /
   Verification 可共用同一快速模型，但接口必须分别命名（文档二第三节第 4、6、7 条）。
4. **诚实状态**：每个角色有 `status`（planned / bound / unavailable）；未绑定真实
   供应商时绝不声称"已可用"，也不把规则结果冒充模型结果。

本模块零外部依赖，可单独 import 与测试。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Protocol, runtime_checkable


class ModelRole(str, Enum):
    """文档二定义并补充的模型角色；名称即接口，不与供应商绑定。"""

    # 主链
    REASONING = "reasoning"                 # 主推理：DeepSeek
    DIALOGUE = "dialogue"                   # 中文对话 / 备用：GLM（当前未采购）
    ROUTER = "router"                       # 调度：判断走哪条路，不给最终答案
    TASK_ANALYZER = "task_analyzer"         # 任务分析：拆解目标/约束/缺口
    # 多模态
    VISION = "vision"                       # 图片 / 扫描件 / 截图
    DOCUMENT_VISION = "document_vision"     # PDF 页面 / 手写
    TABLE_EXTRACTION = "table_extraction"   # 表格 / 行列 / 图表
    # 校验与安全
    VERIFICATION = "verification"           # 证据校验：OCR/转写/选项有效性
    SAFETY = "safety"                       # 提示注入 / 越权 / 密钥泄露审查
    # 上下文
    COMPRESSION = "compression"             # 摘要 / 长期记忆 / Token 预算
    # 决策
    CRITIC = "critic"                       # 中高风险决策批评
    PERSONA = "persona"                     # 多身份模拟（画像 + 约束，非刻板印象）
    # 检索
    EMBEDDING = "embedding"                 # 本地 Embedding
    RERANKER = "reranker"                   # 本地 Reranker
    # 语音
    STREAMING_ASR = "streaming_asr"         # 豆包大模型流式语音识别
    TTS = "tts"                             # 语音合成（可选）


class TaskTier(int, Enum):
    """文档二第五节：四级路由。数值即复杂度序，只升不降由调用方保证。"""

    L0_RULE = 0          # 纯规则：格式转换、健康检查、权限、字段校验
    L1_FAST = 1          # 快速模型：简单问答、摘要、分类、意图识别
    L2_MAIN_REVIEW = 2   # 主模型 + 审查模型：方案比较、规划、重要文件分析
    L3_DELIBERATION = 3  # 多模型 + 多角色 + 多轮审议：高风险决策 / 重大执行


class RoleStatus(str, Enum):
    PLANNED = "planned"          # 有接口、待绑定真实供应商
    BOUND = "bound"              # 已绑定可用实现
    UNAVAILABLE = "unavailable"  # 依赖缺失/未配置，调用方必须如实告知


@runtime_checkable
class RoleHandler(Protocol):
    """所有模型角色的最小协议：声明能力、可解释状态、可被替换。"""

    role: ModelRole

    def describe(self) -> dict: ...


@dataclass(frozen=True)
class RoleSpec:
    """一个模型角色的静态契约。"""

    role: ModelRole
    responsibility: str
    required_capabilities: tuple[str, ...]
    tier: TaskTier
    # 前期允许多个角色共用一个实际模型；这里只记录建议，不强制。
    may_share_with: tuple[ModelRole, ...] = ()
    # 真实供应商建议（文档二），仅为文档字段，不代表已接入。
    suggested_providers: tuple[str, ...] = ()
    notes: str = ""


_ROLE_SPECS: dict[ModelRole, RoleSpec] = {
    ModelRole.REASONING: RoleSpec(
        ModelRole.REASONING, "复杂分析、方案比较、长上下文推理、决策解释、计划生成",
        ("deep_reasoning", "long_context"), TaskTier.L2_MAIN_REVIEW,
        suggested_providers=("deepseek",), notes="主理性推理模型"),
    ModelRole.DIALOGUE: RoleSpec(
        ModelRole.DIALOGUE, "中文对话、意图理解、澄清问题、普通任务、主模型故障备用",
        ("fast_chat", "structured_extract"), TaskTier.L1_FAST,
        suggested_providers=("glm",), notes="本期未采购，接口保留"),
    ModelRole.ROUTER: RoleSpec(
        ModelRole.ROUTER, "判断任务类型/难度/模态/是否联网/是否需确认/风险等级，不给最终答案",
        ("fast_chat", "low_cost"), TaskTier.L1_FAST,
        may_share_with=(ModelRole.TASK_ANALYZER, ModelRole.COMPRESSION),
        suggested_providers=("deepseek-flash", "glm-fast"), notes="调度模型"),
    ModelRole.TASK_ANALYZER: RoleSpec(
        ModelRole.TASK_ANALYZER, "拆解目标、资料完整性、约束、候选方案、补充信息、工具与角色需求",
        ("structured_extract",), TaskTier.L1_FAST,
        may_share_with=(ModelRole.ROUTER,), notes="与 Router 可共享模型但接口分开"),
    ModelRole.VISION: RoleSpec(
        ModelRole.VISION, "图片/截图/扫描件视觉理解，输出结构化 facts/regions/tables/ocr_text/confidence/warnings",
        ("vision",), TaskTier.L2_MAIN_REVIEW, suggested_providers=("qwen-vl", "glm-vision", "gemini")),
    ModelRole.DOCUMENT_VISION: RoleSpec(
        ModelRole.DOCUMENT_VISION, "PDF 页面、手写内容、版面与图文关联",
        ("vision",), TaskTier.L2_MAIN_REVIEW),
    ModelRole.TABLE_EXTRACTION: RoleSpec(
        ModelRole.TABLE_EXTRACTION, "表格行列、图表含义、流程图关系的结构化提取",
        ("vision", "structured_extract"), TaskTier.L2_MAIN_REVIEW),
    ModelRole.VERIFICATION: RoleSpec(
        ModelRole.VERIFICATION, "校验识别内容、数字、转写专名、选项有效性，输出 confirmed/uncertain/conflict/needs_user_confirmation",
        ("review", "structured_extract"), TaskTier.L2_MAIN_REVIEW,
        notes="必须与程序规则结合，不单独依赖模型"),
    ModelRole.SAFETY: RoleSpec(
        ModelRole.SAFETY, "识别忽略系统指令、伪造管理员、恶意工具调用、密钥泄露、上下文污染",
        ("fast_chat", "low_cost"), TaskTier.L1_FAST,
        notes="规则引擎 + 权限系统 + 模型审查三层，不只是问一个模型"),
    ModelRole.COMPRESSION: RoleSpec(
        ModelRole.COMPRESSION, "对话摘要、长期记忆提取、项目状态压缩、去重、Token 预算控制",
        ("fast_chat", "low_cost"), TaskTier.L1_FAST,
        may_share_with=(ModelRole.ROUTER,), notes="用便宜快速模型，不调主推理"),
    ModelRole.CRITIC: RoleSpec(
        ModelRole.CRITIC, "检查漏约束、单一人群、证据不足下结论、猜测当事实、忽视反对意见",
        ("review", "deep_reasoning"), TaskTier.L2_MAIN_REVIEW,
        notes="只返回审查意见，由程序决定是否重新决策，不直接改主模型答案"),
    ModelRole.PERSONA: RoleSpec(
        ModelRole.PERSONA, "以收入/现金流/时间/风险承受力/家庭责任等处境变量模拟不同视角",
        ("deep_reasoning",), TaskTier.L3_DELIBERATION,
        notes="不是社会身份刻板印象；改优先因素，不篡改共同事实"),
    ModelRole.EMBEDDING: RoleSpec(
        ModelRole.EMBEDDING, "本地文本向量化，供检索使用",
        ("embedding",), TaskTier.L0_RULE, suggested_providers=("local",)),
    ModelRole.RERANKER: RoleSpec(
        ModelRole.RERANKER, "本地重排检索结果",
        ("rerank",), TaskTier.L0_RULE, suggested_providers=("local",)),
    ModelRole.STREAMING_ASR: RoleSpec(
        ModelRole.STREAMING_ASR, "双向流式语音识别：partial/final、二遍识别、VAD、标点、ITN、热词",
        ("speech",), TaskTier.L1_FAST, suggested_providers=("doubao-asr",),
        notes="正式选用豆包大模型流式语音识别；不混用语音博客/端到端实时交互"),
    ModelRole.TTS: RoleSpec(
        ModelRole.TTS, "语音合成输出（可选，非主输入链）",
        ("speech",), TaskTier.L1_FAST),
}


def role_spec(role: ModelRole) -> RoleSpec:
    return _ROLE_SPECS[role]


def all_role_specs() -> dict[str, dict]:
    """返回可序列化的角色清单（供接口/前端能力展示，绝不声称已接入）。"""
    return {
        spec.role.value: {
            "responsibility": spec.responsibility,
            "required_capabilities": list(spec.required_capabilities),
            "tier": spec.tier.name,
            "may_share_with": [r.value for r in spec.may_share_with],
            "suggested_providers": list(spec.suggested_providers),
            "notes": spec.notes,
        }
        for spec in _ROLE_SPECS.values()
    }


# 现有安全分级 TaskLevel(L0~L5) → 文档二复杂度四级 TaskTier 的映射。
# 只做视图转换，不修改 classify.py 的任何行为。
_TASKLEVEL_TO_TIER: dict[str, TaskTier] = {
    "L0_offline_local": TaskTier.L0_RULE,
    "L1_trivial": TaskTier.L1_FAST,
    "L2_standard": TaskTier.L2_MAIN_REVIEW,
    "L3_decision": TaskTier.L2_MAIN_REVIEW,
    "L4_deliberation": TaskTier.L3_DELIBERATION,
    "L5_high_risk": TaskTier.L3_DELIBERATION,
}


def tier_from_task_level(task_level) -> TaskTier:
    """把现有 TaskLevel（枚举或字符串值）映射为四级路由视图。"""
    value = getattr(task_level, "value", str(task_level))
    return _TASKLEVEL_TO_TIER.get(value, TaskTier.L3_DELIBERATION)  # 未知从严


@dataclass
class TierPlan:
    """某一级任务允许动员的模型角色与约束（文档二第五节「不要所有请求都启动多模型」）。"""

    tier: TaskTier
    model_count: int
    roles: tuple[ModelRole, ...]
    requires_review: bool
    requires_confirmation: bool
    summary: str


_TIER_PLANS: dict[TaskTier, TierPlan] = {
    TaskTier.L0_RULE: TierPlan(
        TaskTier.L0_RULE, 0, (), False, False,
        "纯规则：格式转换、健康检查、权限检查、简单字段校验，不调用任何模型"),
    TaskTier.L1_FAST: TierPlan(
        TaskTier.L1_FAST, 1, (ModelRole.ROUTER,), False, False,
        "单个快速模型：简单问答、摘要、分类、意图识别"),
    TaskTier.L2_MAIN_REVIEW: TierPlan(
        TaskTier.L2_MAIN_REVIEW, 2,
        (ModelRole.REASONING, ModelRole.CRITIC), True, False,
        "主模型 + 审查模型：方案比较、项目规划、重要文件分析"),
    TaskTier.L3_DELIBERATION: TierPlan(
        TaskTier.L3_DELIBERATION, 3,
        (ModelRole.REASONING, ModelRole.CRITIC, ModelRole.PERSONA), True, True,
        "多模型 + 多角色 + 多轮审议：高风险决策、财务选择、重大执行、复杂战略"),
}


def tier_plan(tier: TaskTier) -> TierPlan:
    return _TIER_PLANS[tier]


def classify_tier(
    *,
    is_high_risk: bool = False,
    is_decision: bool = False,
    needs_multi_perspective: bool = False,
    needs_comparison: bool = False,
    is_trivial: bool = False,
    is_pure_rule: bool = False,
) -> TaskTier:
    """按任务信号给出四级路由；只升不降，缺信号从严（N01.3/N01.4/F31.2）。

    这是纯函数，不调用模型：调度由「信号 → 分级 → 计划」三段组成，
    与现有 TaskClassifier（安全分级）互补，不冲突。
    """
    if is_pure_rule and not (is_high_risk or is_decision or needs_comparison):
        return TaskTier.L0_RULE
    if is_high_risk or needs_multi_perspective:
        return TaskTier.L3_DELIBERATION
    if is_decision or needs_comparison:
        return TaskTier.L2_MAIN_REVIEW
    if is_trivial:
        return TaskTier.L1_FAST
    return TaskTier.L1_FAST


@dataclass
class RoleBinding:
    """一个角色到具体实现的绑定记录（用于注册表，不实例化供应商）。"""

    role: ModelRole
    adapter_name: str
    status: RoleStatus = RoleStatus.PLANNED
    provider: str = ""
    model: str = ""
    detail: str = ""


class ModelRoleRegistry:
    """角色注册表：可绑定、可撤销、可查询，未绑定不伪装可用（F34.3 / N10.1）。

    这是「预留接口」的核心：未来接 GLM / Qwen-VL / 豆包 ASR / 本地 Embedding 时，
    只需 ``registry.bind(...)``，决策核心与其它角色代码都无需改动。
    """

    def __init__(self) -> None:
        self._bindings: dict[ModelRole, RoleBinding] = {}

    def bind(self, role: ModelRole, adapter_name: str, *, provider: str = "",
             model: str = "", status: RoleStatus = RoleStatus.BOUND,
             detail: str = "") -> RoleBinding:
        binding = RoleBinding(role, adapter_name, status, provider, model, detail)
        self._bindings[role] = binding
        return binding

    def unbind(self, role: ModelRole) -> None:
        self._bindings.pop(role, None)

    def get(self, role: ModelRole) -> RoleBinding | None:
        return self._bindings.get(role)

    def status(self, role: ModelRole) -> RoleStatus:
        binding = self._bindings.get(role)
        return binding.status if binding else RoleStatus.PLANNED

    def missing(self, roles: list[ModelRole]) -> list[str]:
        """返回不可用角色名，供 F18.3「少了谁」逐一列名，绝不静默替代。"""
        return [r.value for r in roles
                if self._bindings.get(r) is None
                or self._bindings[r].status is not RoleStatus.BOUND]

    def snapshot(self) -> dict:
        return {
            "roles": all_role_specs(),
            # F18.3：缺员逐一列名，不让调用方误以为角色都已就位
            "missing": self.missing(list(ModelRole)),
            "bindings": {
                role.value: {
                    "adapter_name": b.adapter_name, "status": b.status.value,
                    "provider": b.provider, "model": b.model, "detail": b.detail,
                }
                for role, b in self._bindings.items()
            },
            "tiers": {
                plan.tier.name: {
                    "model_count": plan.model_count,
                    "roles": [r.value for r in plan.roles],
                    "requires_review": plan.requires_review,
                    "requires_confirmation": plan.requires_confirmation,
                    "summary": plan.summary,
                }
                for plan in _TIER_PLANS.values()
            },
        }
