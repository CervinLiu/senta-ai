"""框架补齐全集：把核对登记册里标注的「补齐实现 / 预留接口」做成可调用代码。

诚实边界（务必先读）
--------------------
* 本模块**不调用任何真实模型、不联网、不采购、不发起外部动作**。所有「模型角色」
  相关能力只提供命名接口、结构契约与规则级实现，真实供应商接入是后续实现工作。
* 每个能力都带 ``kind`` 与 ``implementation`` 标注（rule / interface / registry），
  供上层如实展示；绝不把规则结果或接口存在说成「功能已商业化完成」。
* 不修改任何现有主链函数签名；本模块是增量，可单独 import / 单独测试。
"""
from __future__ import annotations

import hashlib
import hmac
import re
from dataclasses import dataclass
from enum import Enum
from typing import Callable

# ────────────────────────────── F06 语气档 / 防迎合 ──────────────────────────────

class ToneStyle(str, Enum):
    """三档表达风格（F06.2）：只改表达，不改事实与限制。"""

    GENTLE = "gentle"
    DIRECT = "direct"
    RIGOROUS = "rigorous"


GUARDRAIL_NOTE = (
    "表达方式可以改变，但事实、限制、证据与风险不得因语气而弱化；"
    "资料不足、目标做不到或风险偏大时仍如实说明，安慰不等于迎合。"
)


def tone_instruction(style: ToneStyle | str) -> dict:
    """返回给模型/渲染层的语气约束（规则级接口，非模型生成）。"""
    style = ToneStyle(style)
    prefix = {
        ToneStyle.GENTLE: "以伙伴口吻、先接住情绪再给结论",
        ToneStyle.DIRECT: "先给结论与关键理由，少铺垫",
        ToneStyle.RIGOROUS: "先列前提、资料与不确定性，再给结论",
    }[style]
    return {
        "kind": "rule", "implementation": "interface",
        "style": style.value, "instruction": prefix,
        "guardrail": GUARDRAIL_NOTE,
        "must_not_change": ["facts", "constraints", "evidence", "risks", "unknowns"],
    }


# ────────────────────────────── N01 意图五分类 ──────────────────────────────

class TaskIntent(str, Enum):
    """N01.1：先判断用户在做什么，再决定走哪条路。"""

    CHAT = "chat"                    # 闲聊 / 倾诉
    ADD_MATERIAL = "add_material"    # 补资料
    SIMPLE_QA = "simple_question"    # 简单问题
    COMPLEX_CHOICE = "complex_choice"  # 复杂选择
    EXECUTE = "execute"              # 要求执行


_INTENT_KEYWORDS: dict[TaskIntent, tuple[str, ...]] = {
    TaskIntent.EXECUTE: ("执行", "帮我做", "发出去", "提交", "下单", "删除", "运行", "execute", "run"),
    TaskIntent.ADD_MATERIAL: ("上传", "这是资料", "补充", "附件", "链接", "这份文件", "material", "upload"),
    TaskIntent.COMPLEX_CHOICE: ("选哪个", "纠结", "该不该", "要不要", "比较", "决策", "权衡", "choose", "decide"),
    TaskIntent.SIMPLE_QA: ("是什么", "怎么理解", "多少钱", "是什么时候", "?", "？", "what is"),
}


def classify_intent(text: str) -> dict:
    """规则级意图识别。

    2.0.0 第三轮起真正的实现在 ``senta.models.routing.classify_intent``（主链用它），
    这里保留同名入口只是为了不破坏既有调用方；两者共用同一套关键词与优先级，
    不允许出现"框架一套、主链另一套"的分裂。
    """
    from senta.models.routing import classify_intent as _impl

    result = _impl(text)
    return {"kind": "rule", "implementation": "interface",
            "intent": result.intent.value, "confidence": result.confidence,
            "signals": result.signals}


# ────────────────────────────── F07.3 外部链接接入（接口，默认不启用） ──────────────────────────────

@dataclass(frozen=True)
class LinkIngestResult:
    ok: bool
    url: str
    content: str = ""
    degrade_reason: str = ""
    source_kind: str = "external_link"


class LinkIngest:
    """外部链接取内容的**命名接口**（F07.3 / F09 链接回查）。

    默认 ``enabled=False``：本轮不联网、不引入 SSRF 面。调用方注入一个
    ``fetcher(url)->str`` 才启用；打不开/缺权限/内容不全必须如实 degrade_reason，
    绝不凭链接名猜内容。真实抓取器（含白名单、超时、大小限制、地区策略 N12）
    是后续实现工作，这里只固定契约。
    """

    def __init__(self, fetcher: Callable[[str], str] | None = None,
                 enabled: bool = False) -> None:
        self.fetcher = fetcher
        self.enabled = enabled and fetcher is not None

    def ingest(self, url: str) -> LinkIngestResult:
        if not re.match(r"^https?://", url or ""):
            return LinkIngestResult(False, url, degrade_reason="仅支持 http/https 链接")
        if not self.enabled or self.fetcher is None:
            return LinkIngestResult(False, url,
                                    degrade_reason="外部链接抓取未启用（未注入已授权的 fetcher）")
        try:
            content = self.fetcher(url)
        except Exception as exc:  # 不回显异常细节里的密钥/内网地址
            return LinkIngestResult(False, url, degrade_reason=f"抓取失败：{type(exc).__name__}")
        if not content or not content.strip():
            return LinkIngestResult(False, url, degrade_reason="链接内容为空或不完整，未据此推断")
        return LinkIngestResult(True, url, content=content)


# ────────────────────────────── N05 自定义决策编号 ──────────────────────────────

@dataclass
class CustomLabel:
    decision_id: str
    label: str
    internal_id: str


class CustomLabelRegistry:
    """N05：可读编号 + 重名避碰 + 不改归属。

    只做「展示名」映射，不复用、不覆盖任何决策 internal_id；同名自动加后缀，
    保证导入旧档案不会借编号改资料归属（与 io/context_file.import_json 一致）。
    """

    def __init__(self) -> None:
        self._by_decision: dict[str, CustomLabel] = {}
        self._labels: set[str] = set()

    def reserve_custom_label(self, decision_id: str, internal_id: str,
                             label: str) -> CustomLabel:
        base = re.sub(r"\s+", " ", (label or "").strip())[:64] or decision_id
        candidate, n = base, 2
        while candidate in self._labels:
            candidate = f"{base} ({n})"
            n += 1
        self._labels.add(candidate)
        entry = CustomLabel(decision_id, candidate, internal_id)
        self._by_decision[decision_id] = entry
        return entry

    def get(self, decision_id: str) -> CustomLabel | None:
        return self._by_decision.get(decision_id)


def custom_decision_label(decision_id: str, internal_id: str, label: str) -> CustomLabel:
    return CustomLabelRegistry().reserve_custom_label(decision_id, internal_id, label)


# ────────────────────────────── F11.2 系统补全方案（规则级） ──────────────────────────────

def suggest_options(problem: str, existing: list[str] | None = None) -> list[dict]:
    """规则级方案补全：只给结构化「待确认」占位，不冒充模型生成、不自动入库。"""
    existing = existing or []
    suggestions = [
        {"name": "维持现状 / 暂不行动", "status": "candidate_needs_user_confirmation",
         "source": "system_template", "why": "任何选择都应有『不改变』作为基线"},
        {"name": "先小范围试点再决定", "status": "candidate_needs_user_confirmation",
         "source": "system_template", "why": "不确定性高时降低一次性投入"},
    ]
    return [{"kind": "rule", "implementation": "interface", "problem": problem,
             "existing_count": len(existing), "suggestions": suggestions,
             "note": "这是模板化候选，必须经用户确认且不替代真实模型生成方案"}]


# ────────────────────────────── F15 支持度表述 ──────────────────────────────

def describe_support(score: float, *, data_basis: str = "",
                     assumptions: list[str] | None = None,
                     could_flip_if: list[str] | None = None) -> dict:
    """F15：把分数解释清楚——数字含义、资料/条件/假设、未知与可能翻转。"""
    return {
        "kind": "rule", "implementation": "interface",
        "display_name": "相对支持度",
        "value": round(float(score), 4),
        "is_probability": False,
        "meaning": "当前证据、约束与权重下的相对比较偏向，不是现实成功概率或模型投票比例",
        "data_basis": data_basis or "未声明具体资料，不能据此声称有充分依据",
        "assumptions": assumptions or [],
        "unknowns_that_could_flip": could_flip_if or [],
        "no_fabricated_precision": True,
    }


# ────────────────────────────── F16 第三选项策略补齐 ──────────────────────────────

THIRD_OPTION_STRATEGIES: tuple[dict, ...] = (
    {"key": "combine", "label": "组合", "implemented": True, "where": "decision/third_option.py"},
    {"key": "stage", "label": "分阶段", "implemented": True, "where": "decision/third_option.py"},
    {"key": "pilot", "label": "试点后扩展", "implemented": True, "where": "decision/third_option.py"},
    {"key": "gather_info", "label": "先补资料再决定", "implemented": True, "where": "decision/third_option.py"},
    {"key": "scale_down", "label": "缩小规模", "implemented": False, "where": "framework/extensions.py(接口)"},
    {"key": "defer", "label": "延期 / 等待信息", "implemented": False, "where": "framework/extensions.py(接口)"},
    {"key": "do_nothing", "label": "都不选 / 暂不行动", "implemented": False, "where": "framework/extensions.py(接口)"},
)


def build_extra_third_option(strategy: str, *, reason: str = "",
                             conditions: str = "") -> dict:
    """为补齐的三类生成带「适用/失效条件」的结构（不伪装已并入主生成器）。"""
    allowed = {"scale_down", "defer", "do_nothing"}
    if strategy not in allowed:
        raise ValueError(f"未知策略：{strategy}")
    label = next(s["label"] for s in THIRD_OPTION_STRATEGIES if s["key"] == strategy)
    return {
        "kind": "rule", "implementation": "interface",
        "strategy": strategy, "name": label,
        "description": reason or f"在原候选之外考虑「{label}」这一路径。",
        "applicable_when": conditions or "原方案均代价过高、或关键前提尚未成立",
        "fails_when": "存在不可推迟的硬约束窗口，或『不行动』本身已被证明代价更高",
        "resolves_conflict": "立即投入与保留选择权之间的冲突",
        "needs_resources": "通常无需新增资源，但需明确『不行动』的时间成本",
        "note": "仅提供结构化候选，未并入 decision/third_option.build_third_option 主逻辑",
    }


# ────────────────────────────── F17 全链条推演 / 三情景 ──────────────────────────────

def rollout_stages(option_name: str) -> dict:
    """F17.2：选后阶段、依赖、失败点、停止条件（规则模板，非预测）。"""
    return {
        "kind": "rule", "implementation": "interface",
        "option": option_name,
        "stages": [
            {"stage": 1, "name": "准备与前置条件", "depends_on": [], "failure_point": "前置资料/授权未齐"},
            {"stage": 2, "name": "小范围执行", "depends_on": [1], "failure_point": "关键假设不成立"},
            {"stage": 3, "name": "评估与纠偏", "depends_on": [2], "failure_point": "指标不可测"},
            {"stage": 4, "name": "扩展或收尾", "depends_on": [3], "failure_point": "成本超上限"},
        ],
        "stop_conditions": ["硬约束被破坏", "阻断性未知出现", "预算/时间超限"],
        "assumptions_marked": True,
        "not_a_forecast": True,
        "note": "推演为结构化模板，不是对未来必然发生的事实断言",
    }


def standard_scenarios() -> list[dict]:
    """F17.3：正常 / 乐观 / 困难三情景 + 失败备选与停止条件（结构定义）。"""
    return [
        {"name": "正常", "bias": "baseline", "changes": {},
         "fallback": "维持推荐", "stop_if": "关键假设被证伪"},
        {"name": "乐观", "bias": "favorable", "changes": {"cost": -0.15, "time": -0.15},
         "fallback": "可提前扩展", "stop_if": "乐观前提缺乏证据支持"},
        {"name": "困难", "bias": "adverse", "changes": {"cost": 0.30, "time": 0.30, "risk": 0.30},
         "fallback": "缩小规模 / 延期 / 暂不行动", "stop_if": "硬约束不满足或资料不足"},
    ]


# ────────────────────────────── N06 决策链九段登记 ──────────────────────────────

DECISION_CHAIN_STAGES: tuple[str, ...] = (
    "understand", "ingest_material", "build_context", "compare", "review",
    "synthesize", "plan", "execute", "retrospect",
)


def chain_status(completed: set[str]) -> dict:
    """返回当前在哪一步、为何等待、哪里失败；支持只重做失败部分。"""
    return {
        "kind": "registry", "implementation": "interface",
        "stages": list(DECISION_CHAIN_STAGES),
        "completed": sorted(completed & set(DECISION_CHAIN_STAGES)),
        "pending": [s for s in DECISION_CHAIN_STAGES if s not in completed],
        "next": next((s for s in DECISION_CHAIN_STAGES if s not in completed), None),
        "note": "登记用骨架；真实端到端串联需接入 client_jobs 各独立任务",
    }


# ────────────────────────────── F25.4 不承诺零幻觉 ──────────────────────────────

HALLUCINATION_DISCLAIMER = (
    "Senta 不承诺零幻觉、绝对正确或精确预测未来。无来源、不确定或互相冲突的内容"
    "会被标记；降低错误的效果必须靠具体案例验证，不能靠声明保证。"
)


# ────────────────────────────── F33 档案章节 / 交接说明 ──────────────────────────────

ARCHIVE_SECTIONS: tuple[str, ...] = (
    "背景", "目标", "候选方案", "来源/证据", "推荐", "分歧/少数意见", "风险",
    "未知", "确认状态", "执行计划", "复盘", "原件或可取回来源",
)


def handoff_note(*, decision_id: str, current_stage: str,
                 status: str = "confirmed") -> dict:
    """F33.5：给其他模型/Agent 的当前状态与续接说明，尽量免于重述背景。"""
    return {
        "kind": "registry", "implementation": "interface",
        "producer": "Senta SDA 2.0.0", "decision_id": decision_id,
        "current_stage": current_stage, "status": status,
        "resume_instruction": "先读取随附机器可读档案与原件来源，核对确认状态后再续接",
        "sections_expected": list(ARCHIVE_SECTIONS),
        "caveat": "不保证任意外部模型无需适配即必然理解；需要对方能读本档案格式",
    }


# ────────────────────────────── N09 来源证明：可持久化签名（跨重启） ──────────────────────────────

class ProvenanceSigner:
    """N09.1/N09.4：来源证明签名与验证，密钥可跨重启持久化。

    现有 provenance/attestation.AttestationSigner 每次构造生成新私钥，旧证明
    重启后无法核验。本类把「签名种子」交给注入的 KV 存储（storage.kv()）保存，
    用 HMAC-SHA256 做内容签名，实现「跨重启/版本仍能验证、内容改动可检出」。
    它不替换现有 Ed25519 证明链，只补齐「验证所需信息可持久」这一环。
    """

    def __init__(self, kv, key: str = "senta:provenance-signing-seed:v2") -> None:
        import secrets
        self._kv = kv
        self._key = key
        seed = kv.get(key) if hasattr(kv, "get") else None
        if not seed:
            seed = secrets.token_hex(32)
            if hasattr(kv, "set"):
                kv.set(key, seed)
        self._seed = str(seed)
        self.key_id = hashlib.sha256(self._seed.encode()).hexdigest()[:16]

    def sign(self, content: str) -> dict:
        mac = hmac.new(self._seed.encode(), content.encode(), hashlib.sha256).hexdigest()
        return {"key_id": self.key_id, "content_sha256": hashlib.sha256(content.encode()).hexdigest(),
                "signature": mac, "algorithm": "hmac-sha256"}

    def verify(self, content: str, envelope: dict) -> dict:
        expected = self.sign(content)
        if envelope.get("key_id") != expected["key_id"]:
            return {"verified": False, "reason": "签发方密钥不匹配"}
        if not hmac.compare_digest(str(envelope.get("signature", "")), expected["signature"]):
            return {"verified": False, "reason": "内容哈希不匹配·内容被篡改"}
        return {"verified": True, "reason": "签名有效"}


# ────────────────────────────── F29.2 按能力选连接器（不写死平台） ──────────────────────────────

def select_connector(manifests: list[dict], capability: str,
                     *, required_scopes: set[str] | None = None) -> dict:
    """按能力标签选连接器，权限不足或不可撤回动作如实标注，不写死平台。"""
    matches = [m for m in manifests if capability in (m.get("capabilities") or [])]
    if required_scopes:
        matches = [m for m in matches
                   if required_scopes.issubset(set(m.get("permission_scopes") or []))]
    if not matches:
        return {"kind": "registry", "implementation": "interface",
                "selected": None, "reason": "没有满足能力与权限的连接器"}
    # 可补偿/幂等的优先，降低重复扣费与不可撤回风险
    matches.sort(key=lambda m: (not m.get("idempotent", False),
                                (m.get("compensation") or {}).get("action") == "none"))
    best = matches[0]
    return {
        "kind": "registry", "implementation": "interface",
        "selected": best.get("connector_id"),
        "candidates": [m.get("connector_id") for m in matches],
        "compensable": (best.get("compensation") or {}).get("action") not in (None, "none"),
        "note": "只做选择，不发起调用；不可撤回动作须由上层如实说明",
    }


# ────────────────────────────── F30.5 / F32.4 交付与预算语义 ──────────────────────────────

DELIVERY_SEMANTICS: dict[str, str] = {
    "notifier_called": "已调用配置的通知器，不等于用户已收到",
    "delivered": "有外部送达回执（本轮无真实通知器，不声称 delivered）",
    "unavailable": "通知器未配置或不可用，如实标注",
}


def budget_policy(*, used_cny: float, limit_cny: float) -> dict:
    """F32.4：接近/超过预算时给出「说明/降级/等待确认」，而不是只抛错。"""
    ratio = used_cny / limit_cny if limit_cny > 0 else 1.0
    if ratio >= 1.0:
        action, label = "wait_for_confirmation", "已超预算：停止新调用并等待用户确认"
    elif ratio >= 0.8:
        action, label = "degrade_with_notice", "接近预算：降级到规则/快速模型并说明"
    else:
        action, label = "proceed", "预算充足"
    return {
        "kind": "rule", "implementation": "interface",
        "used_cny": round(used_cny, 4), "limit_cny": round(limit_cny, 4),
        "ratio": round(ratio, 4), "action": action, "label": label,
        "note": "策略建议，不改变现有 gateway 的 BudgetExceededError 硬边界",
    }


def deletion_notice(*, backup_retained: bool = True,
                    audit_retained: bool = True) -> dict:
    """F35.3：删除时如实告知备份/审计保留范围。"""
    return {
        "kind": "registry", "implementation": "interface",
        "message": (
            "主数据及派生正文已删除，项目名与描述已脱敏；以下记录按策略保留，"
            "不会在摘要中继续使用已删数据"
        ),
        "retained": {
            "backup": backup_retained, "audit_event": audit_retained,
            "deliberation_audit_event": audit_retained,
        },
        "boundaries": {
            "backup": "备份按策略保留，其中含删除前的数据快照与原件副本，恢复功能依赖它；如需彻底清除请单独删除备份",
            "audit_event": "审计事件保留事件类型、状态与标识；部分事件（如决策创建/更新）的 payload 可能含问题陈述或字段名，不承诺为零正文",
        },
    }


# ────────────────────────────── N11.3 跨语言事实锁定 ──────────────────────────────

@dataclass
class FactLock:
    """N11.3：同一事实/数字/限制/执行含义跨语言保持一致的可校验锚。"""

    numbers: tuple[float, ...] = ()
    constraints: tuple[str, ...] = ()
    decisions: tuple[str, ...] = ()

    def fingerprint(self) -> str:
        payload = f"{sorted(self.numbers)}|{sorted(self.constraints)}|{sorted(self.decisions)}"
        return hashlib.sha256(payload.encode()).hexdigest()[:16]


def assert_cross_language_consistency(locks: dict[str, FactLock]) -> dict:
    """比较各语言版本的事实锚；不一致时列出差异，不静默放过。"""
    fingerprints = {loc: lock.fingerprint() for loc, lock in locks.items()}
    distinct = set(fingerprints.values())
    return {
        "kind": "rule", "implementation": "interface",
        "consistent": len(distinct) <= 1,
        "fingerprints": fingerprints,
        "mismatched_locales": [loc for loc, fp in fingerprints.items()
                               if len(distinct) > 1 and list(fingerprints.values()).count(fp) < len(locks)],
    }


# ────────────────────────────── F34.3 统一扩展注册 ──────────────────────────────

class ExtensionRegistry:
    """F34.3：模型 / 解析器 / 连接器 / 执行者 / 角色 / 规则的统一注册点。

    只登记契约与状态，不实例化供应商；``describe`` 可对外暴露「有哪些扩展点、
    哪些已绑定、哪些只是预留」，杜绝「接口存在就算做完」。
    """

    KINDS = ("model", "parser", "connector", "executor", "role", "rule")

    def __init__(self) -> None:
        self._items: dict[str, dict[str, dict]] = {k: {} for k in self.KINDS}

    def register(self, kind: str, name: str, *, status: str = "reserved",
                 contract: str = "", provider: str = "") -> dict:
        if kind not in self.KINDS:
            raise ValueError(f"未知扩展类型：{kind}（可选 {self.KINDS}）")
        entry = {"name": name, "status": status, "contract": contract, "provider": provider}
        self._items[kind][name] = entry
        return entry

    def get(self, kind: str, name: str) -> dict | None:
        return self._items.get(kind, {}).get(name)

    def describe(self) -> dict:
        return {
            "kinds": {k: list(v.values()) for k, v in self._items.items()},
            "totals": {k: len(v) for k, v in self._items.items()},
            "honest_note": "reserved 表示仅预留接口，不等于已实现或已启用",
        }
