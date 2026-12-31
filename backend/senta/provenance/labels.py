"""来源标签（SDA-PRV-001，1.0.16）：四类内容来源标签。

- SentaGenerated      Senta 自主生成，未经人工编辑；
- SentaAssisted       Senta 生成 + 人工辅助（提示/选择/补充），未直接编辑正文；
- SentaEdited         Senta 生成后经人工编辑（编辑事实必须如实标注）；
- SentaDecisionRecord 决策记录（决策链产物，不是自由文本生成）。

标签不可含糊：宁可不标，不可标错——错标等于伪造来源。
"""

from __future__ import annotations

from enum import Enum


class ProvenanceLabel(str, Enum):
    SENTA_GENERATED = "senta_generated"
    SENTA_ASSISTED = "senta_assisted"
    SENTA_EDITED = "senta_edited"
    SENTA_DECISION_RECORD = "senta_decision_record"


ALL_LABELS = tuple(label.value for label in ProvenanceLabel)

# i18n 消息 key（provenance.* ）
LABEL_MESSAGE_KEYS = {
    ProvenanceLabel.SENTA_GENERATED.value: "provenance.senta_generated",
    ProvenanceLabel.SENTA_ASSISTED.value: "provenance.senta_assisted",
    ProvenanceLabel.SENTA_EDITED.value: "provenance.senta_edited",
    ProvenanceLabel.SENTA_DECISION_RECORD.value: "provenance.senta_decision_record",
}


def label_from_text(value: str) -> ProvenanceLabel | None:
    """从字符串解析标签；未知值返回 None（不猜）。"""
    try:
        return ProvenanceLabel(value)
    except ValueError:
        return None


# ─────────────── N09.2 内容角色四分类（与"谁生成的"正交） ───────────────
#
# 既有四类标签回答"这份内容是谁写的、有没有被人工改过"；
# 内容角色回答"这份内容在流程里扮演什么角色"。两者正交，不能互相替代：
# 一份"辅助分析"可能是 Senta 生成后被人工编辑过的，也可能是纯人工写的。

from enum import Enum as _Enum  # noqa: E402  （保持本文件尾部追加，不改上方既有代码）


class ContentRole(_Enum):
    """内容在决策流程中的角色。"""

    NOT_GENERATED = "not_generated"          # 非生成内容：用户原文、外部资料、引用的原始数据
    ASSISTED_ANALYSIS = "assisted_analysis"  # 辅助分析：Senta 帮助分析得出的结论/比较
    REVIEW = "review"                        # 审查意见：挑错、反方、事实核查
    FORMATTING = "formatting"                # 格式处理：排版、翻译、摘要压缩、字段重排


ROLE_LABELS: dict[str, str] = {
    ContentRole.NOT_GENERATED.value: "非生成内容（原文/资料/引用）",
    ContentRole.ASSISTED_ANALYSIS.value: "辅助分析",
    ContentRole.REVIEW.value: "审查意见",
    ContentRole.FORMATTING.value: "格式处理",
}

# 角色 → 默认来源标签：模型分析默认 assisted，审查默认 assisted（人工需另标 edited）
ROLE_DEFAULT_LABEL: dict[str, str] = {
    ContentRole.NOT_GENERATED.value: ProvenanceLabel.SENTA_DECISION_RECORD.value,
    ContentRole.ASSISTED_ANALYSIS.value: ProvenanceLabel.SENTA_ASSISTED.value,
    ContentRole.REVIEW.value: ProvenanceLabel.SENTA_ASSISTED.value,
    ContentRole.FORMATTING.value: ProvenanceLabel.SENTA_GENERATED.value,
}


def role_of_text(value: str) -> ContentRole | None:
    """解析内容角色；未知返回 None（不猜）。"""
    try:
        return ContentRole(value)
    except ValueError:
        return None


def describe_role(role: str, *, label: str | None = None) -> dict:
    """给前端/导出的双标签说明：角色 + 来源标签，缺一不可。"""
    parsed = role_of_text(role)
    if parsed is None:
        return {"available": False, "reason": f"未知内容角色：{role}", "allowed": list(ROLE_LABELS)}
    resolved_label = label if label in ALL_LABELS else ROLE_DEFAULT_LABEL[parsed.value]
    return {
        "available": True,
        "role": parsed.value,
        "role_label": ROLE_LABELS[parsed.value],
        "provenance_label": resolved_label,
        "provenance_message_key": LABEL_MESSAGE_KEYS[resolved_label],
        "note": "角色说明内容在流程中的用途；来源标签说明谁写的、改没改过。两者都要标。",
    }
