"""软权重评分（SDA-DEC-003）。

- 权重归一化；维度值 min-max 归一；direction=min 的维度反转；
- 属性缺失 → 记为 unknown（-1），不臆造 0 分；该维度权重按剩余部分归一；
- 维度别名：cost 缺省取 budget/price/fee/expense（成本即预算，配置与案例常用 budget）；
- 无偏好信息时退化为"所有选项共有数值属性"的等权评分；
- 总分并列时按最高权重维度（偏好顺序在前者优先）的归一分与方向感知原始值确定性决胜；
- 输出 ScoreRow：总分 + 各维度分 + 淘汰标记。程序计算，模型不得直接改分。
"""

from __future__ import annotations

from senta.decision.constraints import soft_constraint_penalties
from senta.domain.context import Constraint, Option, Preference
from senta.domain.decision_result import ScoreRow

# 维度别名：偏好维度在选项属性中缺省时的备选属性名（按顺序取第一个存在的）
_DIMENSION_ALIASES: dict[str, tuple[str, ...]] = {
    "cost": ("budget", "price", "fee", "expense"),
    "time": ("weeks", "days", "duration"),
}
# 无偏好信息时，无法从 Preference 推断方向的维度使用默认方向
_DEFAULT_DIRECTIONS: dict[str, str] = {
    "cost": "min", "budget": "min", "price": "min", "fee": "min", "expense": "min",
    "time": "min", "weeks": "min", "days": "min", "duration": "min", "risk": "min",
}


def normalize_weights(preferences: list[Preference]) -> dict[str, float]:
    raw = {p.dimension: max(0.0, p.weight) for p in preferences}
    total = sum(raw.values())
    if total <= 0:
        # 无偏好信息：等权
        if not raw:
            return {}
        return {k: 1.0 / len(raw) for k, v in raw.items()}
    return {k: v / total for k, v in raw.items()}


def _raw_attribute(option: Option, dimension: str):
    """取选项在维度上的原始值；维度缺省时按别名回退。"""
    if dimension in option.attributes:
        return option.attributes[dimension]
    for alias in _DIMENSION_ALIASES.get(dimension, ()):
        if alias in option.attributes:
            return option.attributes[alias]
    return None


def _common_numeric_dimensions(options: list[Option]) -> list[str]:
    """所有选项共有的数值属性（无偏好信息时的等权兜底维度）。"""
    if not options:
        return []
    common: set[str] = set()
    for option in options:
        keys = {
            k for k, v in option.attributes.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        common = keys if not common else (common & keys)
    return sorted(common)


def _dimension_values(options: list[Option], dimension: str) -> dict[str, float]:
    values: dict[str, float] = {}
    for option in options:
        raw = _raw_attribute(option, dimension)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            values[option.option_id] = float(raw)
    return values


def _min_max(values: dict[str, float], direction: str) -> dict[str, float]:
    if not values:
        return {}
    lo, hi = min(values.values()), max(values.values())
    span = hi - lo
    out: dict[str, float] = {}
    for key, value in values.items():
        norm = 0.5 if span == 0 else (value - lo) / span
        if direction == "min":
            norm = 1.0 - norm
        out[key] = norm
    return out


def _tie_break_keys(
    options: list[Option],
    rows: list[ScoreRow],
    weights: dict[str, float],
    directions: dict[str, str],
) -> dict[str, tuple[float, float]]:
    """为每个选项计算并列决胜键：(最高权重维度归一分, 方向感知原始值)。

    维度排序：权重降序，同权重按偏好列表顺序（stable sort 保持）。
    取该选项第一个有已知分数的维度；都没有则 (0, 0)，最终按 option_id 保证完全确定。
    """
    by_id = {o.option_id: o for o in options}
    row_by_id = {r.option_id: r for r in rows}
    keys: dict[str, tuple[float, float]] = {}
    for option_id, option in by_id.items():
        row = row_by_id.get(option_id)
        key = (0.0, 0.0)
        if row is not None:
            for dimension in sorted(weights, key=lambda d: -weights[d]):
                score = row.dimension_scores.get(dimension)
                if score is None or score < 0:
                    continue
                raw = _raw_attribute(option, dimension)
                if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                    direction = directions.get(dimension) or _DEFAULT_DIRECTIONS.get(dimension, "max")
                    adjusted = float(raw) if direction == "max" else -float(raw)
                    key = (score, adjusted)
                else:
                    key = (score, 0.0)
                break
        keys[option_id] = key
    return keys


def has_comparable_numeric_evidence(rows: list[ScoreRow]) -> bool:
    """是否存在至少一个未淘汰方案的已知数值评分维度。

    ``ScoreRow.dimension_scores`` 中的 ``-1`` 是明确的 unknown；空字典或
    全部为 unknown 时，排序只是稳定展示顺序，不能被解释成有证据的推荐。
    """
    return any(
        not row.eliminated and any(score >= 0 for score in row.dimension_scores.values())
        for row in rows
    )


def recommendation_allowed(rows: list[ScoreRow], unknowns) -> bool:
    """统一的最终推荐门：数值依据 + 无阻断性未知 + 至少一个可行方案。

    该规则必须同时用于主评估、情景推演和多次自决；不得由模型、softmax
    或稳定排序在证据不足时补造概率或推荐。
    """
    return (
        any(not row.eliminated for row in rows)
        and has_comparable_numeric_evidence(rows)
        and not any(bool(getattr(unknown, "blocking", False)) for unknown in unknowns)
    )


def score_options(
    options: list[Option],
    preferences: list[Preference],
    constraints: list[Constraint] | None = None,
    weights_override: dict[str, float] | None = None,
) -> tuple[list[ScoreRow], dict[str, float]]:
    """返回 (评分行, 实际使用权重)。

    缺失属性的选项：该维度记 -1（unknown，非 0 分）并按剩余权重归一。
    """
    constraints = constraints or []
    weights = dict(weights_override) if weights_override else normalize_weights(preferences)
    if not weights:
        # 无偏好信息：退化为共有数值属性等权（不得臆造偏好）
        dims = _common_numeric_dimensions(options)
        weights = {d: 1.0 / len(dims) for d in dims} if dims else {}
    directions = {p.dimension: p.direction for p in preferences}

    penalties = soft_constraint_penalties(options, constraints)

    # 逐维度归一
    dim_norm: dict[str, dict[str, float]] = {}
    for dimension in weights:
        values = _dimension_values(options, dimension)
        direction = directions.get(dimension) or _DEFAULT_DIRECTIONS.get(dimension, "max")
        dim_norm[dimension] = _min_max(values, direction)

    rows: list[ScoreRow] = []
    for option in options:
        dimension_scores: dict[str, float] = {}
        total = 0.0
        weight_used = 0.0
        for dimension, weight in weights.items():
            norm = dim_norm.get(dimension, {}).get(option.option_id)
            if norm is None:
                dimension_scores[dimension] = -1.0  # -1 表示"资料缺失"，非 0 分
                continue
            dimension_scores[dimension] = round(norm * penalties.get(option.option_id, 1.0), 6)
            total += weight * dimension_scores[dimension]
            weight_used += weight
        # 权重重新分配：缺失维度不计入，按已用权重归一
        if weight_used > 0:
            total = total / weight_used * sum(weights.values())
        rows.append(
            ScoreRow(
                option_id=option.option_id,
                option_name=option.name,
                total_score=round(total, 6),
                dimension_scores=dimension_scores,
            )
        )

    # 确定性排序：总分降序 → 并列时按最高权重维度决胜 → option_id 保证可复现
    tie_keys = _tie_break_keys(options, rows, weights, directions)
    rows.sort(
        key=lambda r: (-r.total_score, -tie_keys[r.option_id][0], -tie_keys[r.option_id][1], r.option_id)
    )
    return rows, weights
