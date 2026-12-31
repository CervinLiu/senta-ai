"""Senta 统一身份策略（SDA-IDN-001，1.0.16）。

规则（Senta 是对外唯一身份）：
- 所有对外输出一律以 Senta 身份呈现，不得冒充底层模型供应商；
- 不得宣称自己是 OpenAI / Anthropic / Google / 百度 / 阿里等具体供应商或模型；
- 多模型协同时可以（如实）披露"由多个模型协同生成"，但不得逐一点名冒充某个模型；
- 披露是"如实说明机制"，不是"暴露供应商机密"——只说"多模型协同"，不说模型清单以外的实现细节。

本模块只定义策略与文案，检测与改写分别在 detector / normalizer。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from senta.i18n import DEFAULT_LOCALE, t

BRAND_NAME = "Senta"


@dataclass(frozen=True)
class IdentityPolicy:
    """身份策略（不可变：策略被改 = 身份被改，必须显式构造新实例）。"""

    brand_name: str = BRAND_NAME
    allow_multi_model_disclosure: bool = True
    allow_vendor_attribution: bool = False   # 默认禁止把供应商写进对外身份
    extra_forbidden_terms: tuple[str, ...] = field(default_factory=tuple)

    # ---------- 声明文案 ----------

    def self_introduction(self, locale: str = DEFAULT_LOCALE) -> str:
        """统一自我介绍（四语言）。"""
        return t("identity.self_intro", locale)

    def no_impersonation_note(self, locale: str = DEFAULT_LOCALE) -> str:
        return t("identity.no_impersonation", locale)

    def multi_model_disclosure(self, models: list[str] | None = None,
                               locale: str = DEFAULT_LOCALE) -> str:
        """多模型协同如实披露（models 为参与方类别名，可为空）。"""
        if not self.allow_multi_model_disclosure:
            return ""
        label = ", ".join(models) if models else "multi-model"
        return t("identity.multi_model_disclosure", locale, models=label)

    # ---------- 注入给模型的提示词片段 ----------

    def system_prompt_fragment(self, locale: str = DEFAULT_LOCALE) -> str:
        """身份约束片段：注入模型系统提示，降低冒充概率（事后仍由 normalizer 兜底）。"""
        return (
            f"[身份约束] 你是 {self.brand_name}，一个决策助手。"
            f"不得自称或暗示自己是任何其他 AI 模型或供应商的产品。"
            f"若本次回答由多个模型协同生成，请如实说明“由多个模型协同生成”。"
        )

    def guardrails(self) -> dict:
        """机器可读策略（供审计与测试断言）。"""
        return {
            "brand_name": self.brand_name,
            "allow_multi_model_disclosure": self.allow_multi_model_disclosure,
            "allow_vendor_attribution": self.allow_vendor_attribution,
        }


# 默认策略实例
SENTA_IDENTITY_POLICY = IdentityPolicy()
