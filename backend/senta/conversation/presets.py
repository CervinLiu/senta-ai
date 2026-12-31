"""F19.1 处境变量预置：收入与家庭责任，不是人口统计标签。

为什么要预置
------------
同一份方案，月入 8000 且有家庭责任的人，和没有负担的人，结论往往不同。
但让用户从零写"我的处境变量"太重，于是给一组**可编辑的预置**：

* 收入：稳定 / 有波动 / 暂无
* 现金流松紧：有余 / 刚好 / 吃紧
* 家庭责任：无 / 需要照顾家人 / 主要经济来源

这些是**处境**，不是身份。它们只影响偏好权重与审议视角，不进入任何人群推断，
也不会写进用户画像（画像与合成视角严格分离，SDA-CONV-003）。
"""

from __future__ import annotations

# 预置项：id / 标签 / 变量取值 / 对权重的建议（未归一化原始值）
INCOME_PRESETS: tuple[dict, ...] = (
    {"key": "stable", "label": "收入稳定", "variables": {"income_stability": 0.9},
     "weights": {"cost": 0.25, "risk": 0.25, "value": 0.3, "feasibility": 0.2}},
    {"key": "volatile", "label": "收入有波动", "variables": {"income_stability": 0.4},
     "weights": {"cost": 0.4, "risk": 0.35, "value": 0.15, "feasibility": 0.1}},
    {"key": "none", "label": "暂无收入", "variables": {"income_stability": 0.1},
     "weights": {"cost": 0.5, "risk": 0.35, "value": 0.1, "feasibility": 0.05}},
)

CASHFLOW_PRESETS: tuple[dict, ...] = (
    {"key": "roomy", "label": "现金流有余", "variables": {"cashflow_slack": 0.8},
     "weights": {"cost": 0.15, "value": 0.4, "risk": 0.25, "feasibility": 0.2}},
    {"key": "tight", "label": "刚好打平", "variables": {"cashflow_slack": 0.5},
     "weights": {"cost": 0.3, "value": 0.3, "risk": 0.25, "feasibility": 0.15}},
    {"key": "strained", "label": "现金流吃紧", "variables": {"cashflow_slack": 0.2},
     "weights": {"cost": 0.45, "value": 0.2, "risk": 0.3, "feasibility": 0.05}},
)

FAMILY_PRESETS: tuple[dict, ...] = (
    {"key": "none", "label": "暂无家庭负担", "variables": {"family_duty": 0.1},
     "weights": {"cost": 0.25, "value": 0.35, "risk": 0.2, "feasibility": 0.2}},
    {"key": "care", "label": "需要照顾家人", "variables": {"family_duty": 0.6},
     "weights": {"cost": 0.3, "value": 0.25, "risk": 0.3, "feasibility": 0.15}},
    {"key": "breadwinner", "label": "家庭主要经济来源", "variables": {"family_duty": 0.9},
     "weights": {"cost": 0.3, "risk": 0.4, "value": 0.2, "feasibility": 0.1}},
)

PRESET_GROUPS: dict[str, tuple[dict, ...]] = {
    "income": INCOME_PRESETS,
    "cashflow": CASHFLOW_PRESETS,
    "family": FAMILY_PRESETS,
}


def list_presets() -> dict:
    """给前端的一览：三组、每组的可选项与它会怎么改权重。"""
    return {
        "groups": {
            name: [
                {"key": item["key"], "label": item["label"],
                 "variables": item["variables"], "suggested_weights": item["weights"]}
                for item in items
            ]
            for name, items in PRESET_GROUPS.items()
        },
        "note": "这些是可编辑的处境预置，不是人口标签；选完后可逐项修改。",
        "demographic_inference_used": False,
    }


def build_variables(selection: dict) -> dict:
    """按选择合并变量。未知 key 直接报错，避免静默忽略用户意图。"""
    variables: dict = {}
    weights: dict[str, float] = {}
    chosen_labels: list[str] = []
    for group, key in (selection or {}).items():
        items = PRESET_GROUPS.get(group)
        if items is None:
            raise ValueError(f"未知预置组：{group}（可选 {sorted(PRESET_GROUPS)}）")
        match = next((i for i in items if i["key"] == key), None)
        if match is None:
            raise ValueError(f"预置组 {group} 无选项 {key}（可选 {[i['key'] for i in items]}）")
        variables.update(match["variables"])
        for dim, weight in match["weights"].items():
            weights[dim] = round(weights.get(dim, 0.0) + weight, 6)
        chosen_labels.append(match["label"])
    total = sum(weights.values()) or 1.0
    normalized = {d: round(w / total, 4) for d, w in weights.items()}
    return {
        "variables": variables,
        "weights": normalized,
        "labels": chosen_labels,
        "is_demographic": False,
        "note": "处境变量只用于调整权重与视角，不用于推断人口属性。",
    }


def build_perspective_payload(selection: dict, name: str = "我的处境") -> dict:
    """把预置变成一条可保存的审议视角（PerspectiveProfile 的入参）。"""
    built = build_variables(selection)
    return {
        "name": name,
        "description": "按我的实际处境设置的视角：" + "、".join(built["labels"]),
        "variables": built["variables"],
        "dimension_weights": built["weights"],
        "source": "user_selected",
        "is_synthetic": True,
        "demographic_inference_used": False,
    }
