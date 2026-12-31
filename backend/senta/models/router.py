"""多维模型路由（SDA-MOD-008）：按 token 用量、费用、延迟、能力、隐私与预算选择模型，并记录路由决策依据。

设计要点：
- 硬过滤（不合格直接出局，理由留痕）：能力不支持、隐私策略不符（local_only）、
  估算 token 超出上下文上限、估算费用超出剩余预算；
- 软评分（线性可解释）：score = priority - cost_cny*COST_WEIGHT - latency_ms*LATENCY_WEIGHT；
  priority 为配置静态优先（越大越优先），费用与延迟为动态估计（延迟实测优先）；
- 决策记录 RouteDecision：chosen / chain / rejected（含原因）/ scores / 估算值与理由——
  路由"为什么选它"必须可复现、可审计，不是黑盒；
- 延迟观测：网关每次成功调用回填 observe(adapter, latency_ms)，滚动窗口平均，
  路由用实测延迟而非静态猜测（无实测时回退 latency_hint_ms）。
"""

from __future__ import annotations

from dataclasses import dataclass, field

# 评分权重（线性模型，可解释、可复现；调整需改测试）
COST_WEIGHT = 50.0     # 每元人民币费用的扣分
LATENCY_WEIGHT = 0.002  # 每毫秒延迟的扣分
_PRIORITY_SCALE = 100.0  # priority 分值与费用/延迟扣分的量纲桥


@dataclass
class RoutingCandidate:
    """一个可路由的模型候选（对应一个已注册适配器）。"""

    name: str
    priority: float = 0.0                  # 静态优先分（越大越优先）
    privacy: str = "cloud"                 # local | cloud（local_only 策略下只收 local）
    cost_per_1k_tokens_cny: float = 0.0    # 每千 token 估算费用（输入+输出合计）
    latency_hint_ms: int = 1000            # 无实测时的静态延迟提示
    token_limit: int = 0                   # 上下文 token 上限；0 = 不限
    supports: set[str] = field(default_factory=set)  # 能力标签；空 = 不限制

    def to_dict(self) -> dict:
        return {
            "name": self.name, "priority": self.priority, "privacy": self.privacy,
            "cost_per_1k_tokens_cny": self.cost_per_1k_tokens_cny,
            "latency_hint_ms": self.latency_hint_ms, "token_limit": self.token_limit,
            "supports": sorted(self.supports),
        }


@dataclass
class RouteDecision:
    """一次路由决策的完整依据（可复现、可审计）。"""

    capability: str
    chosen: str
    chain: list[str]
    rejected: list[dict]           # [{"name":..., "reason":...}]
    scores: dict[str, float]       # 合格候选的评分
    estimated_cost_cny: float
    estimated_latency_ms: int
    reasons: list[str]             # 入选理由（人类可读）
    degraded: bool = False         # 无合格候选 → 回退静态路由
    fallback_used: str = ""        # 降级时实际使用的链

    def to_dict(self) -> dict:
        return {
            "capability": self.capability, "chosen": self.chosen, "chain": list(self.chain),
            "rejected": list(self.rejected), "scores": dict(self.scores),
            "estimated_cost_cny": self.estimated_cost_cny,
            "estimated_latency_ms": self.estimated_latency_ms,
            "reasons": list(self.reasons), "degraded": self.degraded,
            "fallback_used": self.fallback_used,
        }


class ModelRouter:
    """多维路由器：硬过滤 + 线性评分 + 实测延迟观测 + 决策留痕。"""

    def __init__(
        self,
        candidates: dict[str, RoutingCandidate] | None = None,
        privacy_policy: str = "any",      # any | local_only
        latency_window: int = 20,         # 实测延迟滚动窗口大小
    ) -> None:
        self.candidates: dict[str, RoutingCandidate] = dict(candidates or {})
        self.privacy_policy = privacy_policy
        self.latency_window = max(1, int(latency_window))
        self._latency_samples: dict[str, list[int]] = {}

    # ---------- 配置 ----------

    def add_candidate(self, candidate: RoutingCandidate) -> None:
        self.candidates[candidate.name] = candidate

    # ---------- 延迟观测 ----------

    def observe(self, adapter: str, latency_ms: int) -> None:
        """网关每次成功调用回填实测延迟（滚动窗口）。"""
        samples = self._latency_samples.setdefault(adapter, [])
        samples.append(max(0, int(latency_ms)))
        if len(samples) > self.latency_window:
            del samples[: len(samples) - self.latency_window]

    def estimated_latency(self, name: str) -> int:
        samples = self._latency_samples.get(name) or []
        if samples:
            return int(sum(samples) / len(samples))
        candidate = self.candidates.get(name)
        return candidate.latency_hint_ms if candidate else 1000

    # ---------- 估算 ----------

    def estimate_cost_cny(self, name: str, tokens: int) -> float:
        candidate = self.candidates.get(name)
        if candidate is None:
            return 0.0
        return candidate.cost_per_1k_tokens_cny * tokens / 1000.0

    # ---------- 路由决策 ----------

    def decide(
        self,
        capability: str,
        estimated_tokens: int = 0,
        require_privacy: str = "any",
        budget_remaining_cny: float | None = None,
    ) -> RouteDecision:
        """返回排序后的适配器链与完整决策依据。

        require_privacy="local" 时只收 local 候选；budget_remaining_cny 为剩余预算，
        估算费用超预算的候选出局（防止"选得起但用不起"）。
        """
        privacy_need = "local"
        if require_privacy != "local" and self.privacy_policy != "local_only":
            privacy_need = "any"
        eligible: list[tuple[float, str]] = []
        rejected: list[dict] = []
        costs: dict[str, float] = {}
        latencies: dict[str, int] = {}
        for name, candidate in sorted(self.candidates.items()):
            if candidate.supports and capability not in candidate.supports:
                rejected.append({"name": name, "reason": f"不支持能力 {capability}"})
                continue
            if privacy_need == "local" and candidate.privacy != "local":
                rejected.append({"name": name, "reason": "隐私策略要求 local，该候选为 cloud"})
                continue
            if candidate.token_limit and estimated_tokens > candidate.token_limit:
                rejected.append({"name": name, "reason":
                                f"估算 {estimated_tokens} tokens 超出上限 {candidate.token_limit}"})
                continue
            cost = self.estimate_cost_cny(name, estimated_tokens)
            if budget_remaining_cny is not None and cost > budget_remaining_cny:
                rejected.append({"name": name, "reason":
                                f"估算费用 ¥{cost:.4f} 超出剩余预算 ¥{budget_remaining_cny:.4f}"})
                continue
            latency = self.estimated_latency(name)
            score = (candidate.priority * _PRIORITY_SCALE
                     - cost * COST_WEIGHT - latency * LATENCY_WEIGHT)
            eligible.append((score, name))
            costs[name] = cost
            latencies[name] = latency

        eligible.sort(key=lambda item: (-item[0], item[1]))  # 分降序，同名确定性
        chain = [name for _score, name in eligible]
        scores = {name: round(score, 4) for score, name in eligible}
        chosen = chain[0] if chain else ""
        reasons: list[str] = []
        if chosen:
            best = self.candidates[chosen]
            reasons.append(
                f"{chosen} 综合分最高（priority={best.priority}、估算费用 ¥{costs[chosen]:.4f}、"
                f"估算延迟 {latencies[chosen]}ms）"
            )
            if privacy_need == "local":
                reasons.append("隐私策略 local_only：仅本地候选参与")
            if len(rejected) > 0:
                reasons.append(f"{len(rejected)} 个候选被硬过滤出局（见 rejected）")
        return RouteDecision(
            capability=capability,
            chosen=chosen,
            chain=chain,
            rejected=rejected,
            scores=scores,
            estimated_cost_cny=costs.get(chosen, 0.0),
            estimated_latency_ms=latencies.get(chosen, 0),
            reasons=reasons,
            degraded=not chain,
            fallback_used="",
        )
