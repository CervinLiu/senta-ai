"""风险分级与确认门（SDA-GOV-004）。

高风险动作（付款、发送、报名、公开发布、删除、医疗/法律/金融/招聘等）
默认阻断或必须人工确认；模型不得直接完成。
"""

from __future__ import annotations

from enum import Enum

from senta.core.errors import HighRiskBlockedError, PermissionDeniedError


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


# 高风险动作类别（默认阻断；business 层只允许在显式授权下请求人工确认）
HIGH_RISK_CATEGORIES = {
    "payment", "send_email", "publish", "signup", "delete_data",
    "medical", "legal", "financial", "recruitment", "hardware_write",
}

# F26.1：动作三分类。区别在于「有没有外部副作用」——
# organise 只是整理信息，advise 只是给意见，operate 才会真的改变外部世界。
# 只有 operate 需要走确认门；把整理和建议也拦下来，用户会觉得系统处处设障。
RISK_CATEGORY: dict[str, str] = {
    "organise": "整理：归类、摘要、排序，不改事实也不对外",
    "advise": "建议：给判断与理由，决定权仍在用户",
    "operate": "实际操作：发送、支付、提交、删除、对外发布",
}

_OPERATE_HINTS = ("发送", "发出去", "提交", "支付", "付款", "转账", "下单", "报名",
                  "发布", "删除", "签署", "签约", "打电话", "预约")
_ORGANISE_HINTS = ("整理", "归类", "汇总", "摘要", "排序", "去重", "排版", "翻译")
_ADVISE_HINTS = ("建议", "推荐", "分析", "比较", "评估", "怎么看", "该不该")


def classify_risk_category(action: str) -> str:
    """把动作归到 organise / advise / operate 三类；未知按 operate 从严。"""
    text = str(action or "").strip()
    if text in HIGH_RISK_CATEGORIES:
        return "operate"
    if any(hint in text for hint in _OPERATE_HINTS):
        return "operate"
    if any(hint in text for hint in _ORGANISE_HINTS):
        return "organise"
    if any(hint in text for hint in _ADVISE_HINTS):
        return "advise"
    return "operate"


def requires_confirmation(action: str, declared_level: str = "low") -> bool:
    """F26.1：只有实际操作（或已声明中高风险）才需要确认门。"""
    category = classify_risk_category(action)
    if category == "operate":
        return True
    return classify_action(action, declared_level) in ("medium", "high")


def classify_action(action: str, declared_level: str = "low") -> str:
    if action in HIGH_RISK_CATEGORIES:
        return RiskLevel.HIGH.value
    return declared_level


def check_permission(
    action: str,
    declared_level: str,
    *,
    approved: bool,
    external_execution_allowed: bool = True,
    confirm_required_levels: tuple[str, ...] = ("medium", "high"),
) -> None:
    """执行前权限/确认检查。不通过即抛错。

    - external_execution_allowed=False（competition Profile 默认）时，任何外部执行一律阻断；
    - 风险等级在 confirm_required_levels 内且未获批准 → 阻断。
    """
    level = classify_action(action, declared_level)
    if not external_execution_allowed:
        raise HighRiskBlockedError(
            f"外部执行已被 Profile 关闭（action={action}）",
            details={"action": action, "reason": "external_execution_disabled"},
        )
    if level in confirm_required_levels and not approved:
        raise PermissionDeniedError(
            f"动作需要人工确认（action={action}, level={level}）",
            details={"action": action, "level": level},
        )
    if level == RiskLevel.HIGH.value and not approved:
        raise HighRiskBlockedError(
            f"高风险动作被阻断（action={action}）", details={"action": action}
        )
