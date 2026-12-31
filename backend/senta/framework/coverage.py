"""SDA 框架功能全集逐条核对登记册（文档一 F01–F35 / N01–N12，2026-11-07）。

这是「文档一功能清单 ↔ 现有代码」的**单一事实来源**，供：
* 逐条验收（Manus 按同一 F/N 编号核对）；
* 生成人可读核对表 ``docs/FEATURE-MATRIX-2.0.0.md``；
* ``GET /api/client/framework/coverage`` 之类的只读能力展示；
* 回归测试断言「没有把接口/Mock 冒充完成」。

状态定义（文档一第十一节口径）：
* ``已实现``       —— 有可复用代码且行为成立，保留复用；
* ``部分实现``     —— 骨架/主能力在，缺明确小条目细节；
* ``预留接口``     —— 本轮补齐为明确命名接口（可调用、如实标注状态），未伪装完成；
* ``外部依赖未启用`` —— 需真实供应商 / 硬件 / 凭据 / 服务器，本轮不启用但不删除需求；
* ``未实现/占位``  —— 扫描未找到代码，本轮补接口占位并登记，不假装存在。

严正声明：本表不是「已完成报告」。接口存在 ≠ 功能完成；Mock / 规则结果 ≠ 真实模型；
无凭据的长期需求保留登记，不能自动删除。历史 `*-final.md` 的「全过/已交付」不是本表证据。
"""
from __future__ import annotations

from dataclasses import dataclass

STATUS_IMPLEMENTED = "已实现"
STATUS_PARTIAL = "部分实现"
STATUS_RESERVED = "预留接口"
STATUS_EXTERNAL = "外部依赖未启用"
STATUS_MISSING = "未实现/占位"

VALID_STATUSES = {
    STATUS_IMPLEMENTED, STATUS_PARTIAL, STATUS_RESERVED, STATUS_EXTERNAL, STATUS_MISSING,
}


@dataclass(frozen=True)
class FeatureRow:
    fid: str          # 小条目编号，如 F04.1 / N01.3
    status: str
    evidence: str     # 代码位置或「未找到 + 搜过什么」
    action: str       # 本轮动作：保留复用 / 补齐实现 / 预留接口 / 如实标注 / 登记待启用


def _rows() -> tuple[FeatureRow, ...]:
    # (编号, 状态, 证据, 本轮动作) —— 依据三域只读扫描 + 本轮补齐/预留落点。
    raw: list[tuple[str, str, str, str]] = [
        # ── 一、先理解人，而不是逼人填表 ──
        ("F04.1", STATUS_IMPLEMENTED, "conversation/pipeline.py handle_message；extraction 候选", "保留复用"),
        ("F04.2", STATUS_IMPLEMENTED, "conversation/extraction.py 目标/顾虑/偏好/限制提取", "保留复用"),
        ("F04.3", STATUS_IMPLEMENTED, "conversation/pipeline.py _merge_candidates 入决策背景", "保留复用"),
        ("F06.1", STATUS_IMPLEMENTED, "models/tone.py 三档语气 + client.chat tone 透传；live_models_probe 真实调用验证", "补齐实现：语气档（真实供应商已验证）"),
        ("F06.2", STATUS_IMPLEMENTED, "models/tone.py must_not_change 五类事实 + GUARDRAIL_NOTE", "补齐实现：语气不改事实约束"),
        ("F06.3", STATUS_IMPLEMENTED, "models/tone.check_sycophancy/apply_guardrail：有风险却不提才算违规", "补齐实现：防迎合可执行检查"),
        ("F05.1", STATUS_IMPLEMENTED, "extraction.py:160 缺口追问；checks 十类", "保留复用"),
        ("F05.2", STATUS_IMPLEMENTED, "pipeline.py confirm_understanding(approved,corrections)", "保留复用"),
        ("F05.3", STATUS_IMPLEMENTED, "api/routers/decisions.py /understand 确认门", "保留复用"),
        ("F27.1", STATUS_IMPLEMENTED, "conversation/profile.py 五层画像", "保留复用"),
        ("F27.2", STATUS_IMPLEMENTED, "profile.py 亲口说/临时/推测/未知分层", "保留复用"),
        ("F27.3", STATUS_IMPLEMENTED, "profile.py ProfileService 溯源/增删改/授权", "保留复用"),
        ("F27.4", STATUS_IMPLEMENTED, "isolation/projection.py user_graph_snapshot 只读复用", "保留复用"),
        ("N01.1", STATUS_IMPLEMENTED, "models/routing.classify_intent（五类）+ extensions.classify_intent 委托同一实现", "补齐实现：意图五分类"),
        ("N01.2", STATUS_IMPLEMENTED, "isolation/classify.py L0 离线本地最简路径", "保留复用"),
        ("N01.3", STATUS_IMPLEMENTED, "models/routing.route（L0–L3，只升不降，缺信号从严）", "补齐实现：四级分级路由"),
        ("N01.4", STATUS_IMPLEMENTED, "isolation/classify.py 风险信号只升不降", "保留复用"),
        ("N01.5", STATUS_IMPLEMENTED, "models/routing.router_only / analyze_task（含 schema，模型不可用标 degraded）", "补齐实现：分流与分析分离"),
        # ── 二、读懂材料，不只接收文件 ──
        ("F07.1", STATUS_IMPLEMENTED, "evidence/document.py 六格式 extract_text", "保留复用"),
        ("F07.2", STATUS_IMPLEMENTED, "kernel.py:445 raw_ref 存原件，提取不覆盖", "保留复用"),
        ("F07.3", STATUS_RESERVED, "framework/extensions.py LinkIngest 带失败如实标注", "预留接口：外部链接(默认不启用,见 N12/SSRF 边界)"),
        ("F07.4", STATUS_IMPLEMENTED, "evidence/ingest.py degrade_reason 记录读到了什么", "保留复用"),
        ("F08.1", STATUS_IMPLEMENTED, "evidence/ocr.py 版面层级", "保留复用"),
        ("F08.2", STATUS_IMPLEMENTED, "evidence/vision.py 表格/图表/流程图/relations", "保留复用"),
        ("F08.3", STATUS_IMPLEMENTED, "evidence/vision.py 区域 bbox；domain/evidence EvidenceRegion", "保留复用"),
        ("F08.4", STATUS_IMPLEMENTED, "domain/evidence.EvidenceRegion.uncertain + EvidenceObject.uncertain_regions()/certainty_summary()", "补齐实现：不确定区域显式标记"),
        ("N02.1", STATUS_PARTIAL, "voice/pipeline.py partial/final + VAD", "如实标注：协议层齐"),
        ("N02.2", STATUS_PARTIAL, "voice/pipeline.py 分句/normalize", "如实标注"),
        ("N02.3", STATUS_IMPLEMENTED, "voice/pipeline.py confirm 确认门", "保留复用"),
        ("N02.4", STATUS_IMPLEMENTED, "voice/pipeline.py 时间戳对应音频", "保留复用"),
        ("N02.5", STATUS_EXTERNAL, "voice/cloud.py MockTransport；需豆包流式 ASR 真实样本", "登记待启用：models/roles.STREAMING_ASR"),
        ("F09.1", STATUS_IMPLEMENTED, "evidence/document.py 页码；ingest Fact.source_ids", "保留复用"),
        ("F09.2", STATUS_IMPLEMENTED, "evidence/ingest.py confirm_facts 提取/确认分级", "保留复用"),
        ("F09.3", STATUS_IMPLEMENTED, "kernel.py:461 证据去重", "保留复用"),
        ("F09.4", STATUS_IMPLEMENTED, "kernel.py detect_evidence_conflicts 冲突保留", "保留复用"),
        ("F10.1", STATUS_PARTIAL, "domain/context.py StatementKind 五类(枚举全)", "如实标注：假设/推断无写入路径"),
        ("F10.2", STATUS_IMPLEMENTED, "extraction.py 愿望/事实分对象", "保留复用"),
        ("F10.3", STATUS_IMPLEMENTED, "context/manager.py 仅 FACT 升事实", "保留复用"),
        ("N03.1", STATUS_IMPLEMENTED, "api/routers/decisions.py patch_context 改目标/方案/限制/偏好", "保留复用"),
        ("N03.2", STATUS_IMPLEMENTED, "kernel.py:279 版本记录", "保留复用"),
        ("N03.3", STATUS_IMPLEMENTED, "context/withdrawal.py 撤回后不再支撑", "保留复用"),
        ("N03.4", STATUS_IMPLEMENTED, "kernel.py:365 改后重分析；历史不改写", "保留复用"),
        # ── 三、聊得久、项目多：记得住，不串台 ──
        ("F01.1", STATUS_IMPLEMENTED, "domain/project.ProjectMember + api/client projects/{id}/members 增删查；成员不承担鉴权", "补齐实现：成员字段与端点（本机可增删改查）"),
        ("F01.2", STATUS_IMPLEMENTED, "kernel.py 项目持久化可继续打开", "保留复用"),
        ("F01.3", STATUS_IMPLEMENTED, "ensure_project_tenant 防串台；context_file 导入不覆盖", "保留复用"),
        # 2026-11-08 用户澄清：「不改动账号体系」= 不写死本机登录，而非不介入后端 / 不存数据。
        # 以下 4 条为本轮按该口径补齐的账号级持久化与恢复能力。
        ("F01.4", STATUS_IMPLEMENTED, "auth/account_registry.py 稳定标识→持久租户落 kv_store；client.py bootstrap 可选分支", "补齐实现：数据不再用完即删"),
        ("F01.5", STATUS_IMPLEMENTED, "tests/test_account_persistence.py + account_persistence_probe.py 应用删除后恢复完整记录", "补齐实现：可反复查看/修改/分享"),
        ("F01.6", STATUS_IMPLEMENTED, "AccountRegistry.resolve 内测码 invite→匿名账户 / 本机 local→持久真实账户", "补齐实现：两种身份均落库"),
        ("F01.7", STATUS_IMPLEMENTED, "account_registry.py 可替换解析层；tenant_id 与登录方式解耦，预留邮箱密码登录", "补齐实现：不写死本机登录"),
        # 2026-11-08（第二次澄清）：用户明确要三种登录方式，前两种走普通账户流程，
        # 内测码按游客处理、随机 20 个上限、数据库单独保存。
        ("F01.8", STATUS_IMPLEMENTED, "auth/login_modes.py local 模式：校验码=账号=密码 + 设备指纹绑定；换设备 403 device_mismatch", "补齐实现：本机登录仅本机有效"),
        ("F01.9", STATUS_IMPLEMENTED, "login_modes.py email 模式：邮箱+密码直接注册/登录（未接验证码服务），PBKDF2-HMAC-SHA256 独立盐", "补齐实现：普通账户流程"),
        ("F01.10", STATUS_IMPLEMENTED, "login_modes.py guest 模式：随机内测码上限 20，guest:v1:* 独立命名空间单独保存，按游客（anon-）", "补齐实现：不与商业化账号混存"),
        ("F01.11", STATUS_IMPLEMENTED, "api/client.py /auth/register|login|guest|me；tests/test_login_modes.py + login_modes_probe.py 三方式落库与隔离", "补齐实现：登录只校验，数据仍按租户持久化"),
        ("F02.1", STATUS_IMPLEMENTED, "context/manager.py assemble 长期全量", "保留复用"),
        ("F02.2", STATUS_IMPLEMENTED, "context/retrieval.py HybridRetriever 按需找回", "保留复用"),
        ("F02.3", STATUS_IMPLEMENTED, "context/manager.py 关键不因变长挤掉", "保留复用"),
        ("F02.4", STATUS_IMPLEMENTED, "manager.py:258 摘要回查原文", "保留复用"),
        ("F03.1", STATUS_IMPLEMENTED, "manager.py 摘要保原文", "保留复用"),
        ("F03.2", STATUS_IMPLEMENTED, "manager.py:275 correct_summary 展开/改摘要", "保留复用"),
        ("F03.3", STATUS_IMPLEMENTED, "manager.py 快照；kernel.py rollback_decision", "保留复用"),
        ("F03.4", STATUS_IMPLEMENTED, "context/withdrawal.py:122 回滚不复活撤回材料", "保留复用"),
        ("N04.1", STATUS_IMPLEMENTED, "isolation/task_runtime.py 任务独立目录", "保留复用"),
        ("N04.2", STATUS_IMPLEMENTED, "isolation/projection.py 只读图谱复用", "保留复用"),
        ("N04.3", STATUS_IMPLEMENTED, "isolation/user_guard.py 临时任务不改共享背景", "保留复用"),
        ("N04.4", STATUS_IMPLEMENTED, "user_guard.py 跨用户双重拒绝；导入不越权", "保留复用"),
        ("N04.5", STATUS_IMPLEMENTED, "isolation/sandbox.py 能力门禁+工作区根", "保留复用(应用层隔离，非 OS 级)"),
        ("N05.1", STATUS_IMPLEMENTED, "decision/labels.ReadableLabels（D-2026-0001）+ kernel 分配 + /decisions/{id}/label", "补齐实现：可读编号与自定义标签"),
        ("N05.2", STATUS_IMPLEMENTED, "io/context_file.py import_json 重分配 ID 不覆盖不改归属", "保留复用"),
        # ── 四、正式决策：比较选择，不编答案 ──
        ("F11.1", STATUS_IMPLEMENTED, "domain/context.py DecisionContext 合问题/目标/方案/证据/偏好/约束/未知/确认/版本", "保留复用"),
        ("F11.2", STATUS_IMPLEMENTED, "POST /api/client/decisions/{id}/suggest-options：规则补全候选并标 model_used=False", "补齐实现：系统补全方案（规则生成，未冒充模型）"),
        ("F11.3", STATUS_IMPLEMENTED, "domain/context.Option meaning/cost/resources/risk + missing_fields()", "补齐实现：方案四字段拆分，缺项自报"),
        ("F12.1", STATUS_IMPLEMENTED, "decision/constraints.py 硬约束淘汰/标记", "保留复用"),
        ("F12.2", STATUS_IMPLEMENTED, "constraints.py 区分 violation/missing_data", "保留复用"),
        ("F12.3", STATUS_IMPLEMENTED, "decision/chain.py 无可行方案可不推荐", "保留复用"),
        ("F13.1", STATUS_IMPLEMENTED, "decision/scoring.py 权重生效", "保留复用"),
        ("F13.2", STATUS_IMPLEMENTED, "decision/scenarios.py 改偏好说明影响", "保留复用"),
        ("F13.3", STATUS_IMPLEMENTED, "scoring.py 方向反转/缺数据-1/并列决胜", "保留复用"),
        ("F14.1", STATUS_IMPLEMENTED, "decision/chain.py evaluate 多维比较", "保留复用"),
        ("F14.2", STATUS_IMPLEMENTED, "decision/rationale.option_rationales + DecisionResult.option_rationales", "补齐实现：每个备选单独说理由"),
        ("F14.3", STATUS_IMPLEMENTED, "chain.py _reasons 不只吐分数", "保留复用"),
        ("F15.1", STATUS_IMPLEMENTED, "io/context_file.py build 每条评分行附 support_meaning（describe_support 产出；is_probability=False）", "补齐实现：数字含义随档案导出"),
        ("F15.2", STATUS_IMPLEMENTED, "io/context_file.py support_meaning 内 data_basis/assumptions/unknowns 三项独立成字段", "补齐实现：资料/条件/假设专述，不再挤在一句 note 里"),
        ("F15.3", STATUS_IMPLEMENTED, "decision/rationale.unknown_flips + DecisionResult.unknown_flips（真实调用验证 flips=2）", "补齐实现：未知可能翻转"),
        ("F16.1", STATUS_IMPLEMENTED, "decision/third_option.py scale_down/defer/do_nothing + POST /decisions/{id}/third-option", "补齐实现：三类第三方案接主生成器"),
        ("F16.2", STATUS_IMPLEMENTED, "decision/third_option.py 来源/冲突/代价/风险", "保留复用"),
        ("F16.3", STATUS_IMPLEMENTED, "third_option.py applicable_when/fails_when", "保留复用"),
        ("F17.1", STATUS_IMPLEMENTED, "decision/scenarios.py run_scenario 重算+compare 说明变化", "保留复用"),
        ("F17.2", STATUS_IMPLEMENTED, "decision/rollout.rollout_stages（4 阶段，含依赖/失败点/停止条件）+ GET /rollout", "补齐实现：选后全链条推演"),
        ("F17.3", STATUS_IMPLEMENTED, "decision/rollout.three_scenarios + GET /decisions/{id}/scenarios（假设显式标注）", "补齐实现：正常/乐观/困难三情景"),
        ("F17.4", STATUS_IMPLEMENTED, "domain/context.assumption 标记；scenario 不写成必然", "保留复用"),
        ("N06.1", STATUS_IMPLEMENTED, "decision/labels.CHAIN_STAGES 九段命名 + GET /decisions/{id}/chain + advance_chain()", "补齐实现：九段链命名与推进"),
        ("N06.2", STATUS_IMPLEMENTED, "io/context_file.py 存中间结果；client_jobs 分 stage", "保留复用"),
        ("N06.3", STATUS_PARTIAL, "client_jobs.py _replay 中断辨认", "如实标注：失败只重做部分未串通"),
        ("N06.4", STATUS_PARTIAL, "kernel.py 条件变化重算", "如实标注：为全量重算，非只重做受影响"),
        ("N06.5", STATUS_IMPLEMENTED, "client_jobs.py cancel/续做/已完成辨认", "保留复用"),
        # ── 五、多模型、多身份、多次自决 ──
        ("F18.1", STATUS_IMPLEMENTED, "deliberation/orchestrator.py _model_pool 真实优先/并行", "保留复用"),
        ("F18.2", STATUS_IMPLEMENTED, "orchestrator.py 逐模型独立结果", "保留复用"),
        ("F18.3", STATUS_IMPLEMENTED, "models/roles.py snapshot.missing 全部未绑定角色逐一列名，经 GET /api/client/framework 暴露", "补齐实现：缺员不静默"),
        ("F19.1", STATUS_IMPLEMENTED, "conversation/presets.py 收入/现金流/家庭责任预置 + /presets/perspectives + from-presets", "补齐实现：处境变量预置（不用人口统计推断）"),
        ("F19.2", STATUS_IMPLEMENTED, "orchestrator.py 视角可选可加可调", "保留复用"),
        ("F19.3", STATUS_IMPLEMENTED, "orchestrator.py 事实与优先因素分离", "保留复用"),
        ("F20.1", STATUS_IMPLEMENTED, "deliberation/deliberation.py 首轮独立", "保留复用"),
        ("F20.2", STATUS_IMPLEMENTED, "orchestrator.py R2 带他人摘要可改判", "保留复用"),
        ("F20.3", STATUS_IMPLEMENTED, "deliberation/synthesis.py change_reasons：换首选必须写原因，未说明则如实标注", "补齐实现：改判原因专字段"),
        ("F21.1", STATUS_IMPLEMENTED, "deliberation/synthesis.py 共识/分歧+证据条件", "保留复用"),
        ("F21.2", STATUS_IMPLEMENTED, "decision/rationale.minority_applicability + synthesis.minority_applicability", "补齐实现：少数意见的适用条件"),
        ("F21.3", STATUS_IMPLEMENTED, "synthesis.py 共同盲点检查", "保留复用"),
        ("F22.1", STATUS_IMPLEMENTED, "deliberation.py PerspectiveResponse 角色/模型/轮次；context_snapshot", "保留复用"),
        ("F22.2", STATUS_IMPLEMENTED, "orchestrator.py 失败超时替代是否采用留痕", "保留复用"),
        ("F22.3", STATUS_IMPLEMENTED, "orchestrator.py 审计双轨可回查", "保留复用"),
        ("F23.1", STATUS_IMPLEMENTED, "decision/self_decide.py 六策略多分支", "保留复用"),
        ("F23.2", STATUS_IMPLEMENTED, "domain/decision_result.DecisionBranch 存分支", "保留复用"),
        ("F23.3", STATUS_IMPLEMENTED, "decision/rationale.stability（分差/分支一致性/情景一致性，is_probability=False）", "补齐实现：稳定性指标"),
        ("F24.1", STATUS_IMPLEMENTED, "decision/review.review_third_option：查第三方案是否与处境匹配", "补齐实现：第三方案遗漏/错配审查"),
        ("F24.2", STATUS_IMPLEMENTED, "self_decide.py 反方/失败情景", "保留复用"),
        ("F24.3", STATUS_IMPLEMENTED, "decision/chain.py 回环：不匹配则重生成并写 revisions（含被替换项）", "补齐实现：发现错误回环修正"),
        ("F25.1", STATUS_IMPLEMENTED, "deliberation/marking.py 来源校验；无来源标记", "保留复用"),
        ("F25.2", STATUS_IMPLEMENTED, "extraction.py 防臆造；checks 漏条件", "保留复用"),
        ("F25.3", STATUS_IMPLEMENTED, "models/retry.py is_switchable_error/switch_candidates + client_jobs allow_fallback", "补齐实现：供应商拒收才换模型，超时不重发"),
        ("F25.4", STATUS_IMPLEMENTED, "io/context_file.py build.disclaimer + Markdown 导出版尾声明", "补齐实现：不承诺零幻觉，随档案走"),
        ("N07.1", STATUS_IMPLEMENTED, "validation/checks.py 十类无效输入", "保留复用"),
        ("N07.2", STATUS_IMPLEMENTED, "validation/issues.py 给修改方式+确认门", "保留复用"),
        ("N07.3", STATUS_IMPLEMENTED, "injection/detector.py 忽略规则当材料", "保留复用"),
        ("N07.4", STATUS_IMPLEMENTED, "validation/ 与 identity/ 分离", "保留复用"),
        # ── 六、结果：解释、报告、能接着聊 ──
        ("F33.1", STATUS_IMPLEMENTED, "io/context_file.py export JSON/Markdown/brief", "保留复用"),
        ("F33.2", STATUS_IMPLEMENTED, "io/context_file.py _archive_check：12 章节逐条核对 present/empty/unknown", "补齐实现：档案章节核对表可查"),
        ("F33.3", STATUS_EXTERNAL, "io/data.py backup 含 raw_ref；完整移交需原件可取回", "登记待启用：备份恢复演练"),
        ("F33.6", STATUS_IMPLEMENTED, "client.py capabilities 新增 rule_engine/sharing/account_recovery 如实声明", "补齐实现：模型未验证≠判断分享不可用"),
        ("F33.4", STATUS_IMPLEMENTED, "io/context_file.py import_json 不覆盖他人", "保留复用"),
        ("F33.5", STATUS_IMPLEMENTED, "api/routers/execution.py human_handoff 分支返回 handoff 字段", "补齐实现：交接时自带状态与续接说明"),
        ("N08.1", STATUS_IMPLEMENTED, "identity/policy.py BRAND_NAME 统一身份", "保留复用"),
        ("N08.2", STATUS_IMPLEMENTED, "identity/policy.py multi_model_disclosure", "保留复用"),
        ("N08.3", STATUS_IMPLEMENTED, "domain/model_call.py 回查底层模型", "保留复用"),
        ("N09.1", STATUS_IMPLEMENTED, "provenance/signer.PersistentSigner（HMAC-SHA256，KV 持久种子）+ /provenance/sign", "补齐实现：来源签名可验证"),
        ("N09.2", STATUS_IMPLEMENTED, "provenance/labels.py ContentRole 四类 + /api/client/provenance/roles", "补齐实现：内容角色四分类标签"),
        ("N09.3", STATUS_IMPLEMENTED, "provenance/watermark.py 零宽+局限说明", "保留复用"),
        ("N09.4", STATUS_IMPLEMENTED, "provenance/signer verify_stored：重启后仍可核验；scope=integrity_only_not_truth", "补齐实现：签名跨重启持久"),
        # ── 七、从建议到行动，结果必须回来 ──
        ("F28.1", STATUS_IMPLEMENTED, "domain/execution.PlanTask due_at/estimated_minutes/resources/done_criteria + plan_quality()", "补齐实现：时间/资源/完成标准"),
        ("F28.2", STATUS_IMPLEMENTED, "executors.py 先做什么/何时停止", "保留复用"),
        ("F28.3", STATUS_PARTIAL, "routers/execution.py simulation/human_handoff/status_semantics", "如实标注：外部 Agent 端点未接"),
        ("F28.4", STATUS_IMPLEMENTED, "execution/reconcile.compare：推荐vs实际、预期风险vs实际、指标偏差 + Retrospect.comparison", "补齐实现：预期与实际自动比较"),
        ("F26.1", STATUS_IMPLEMENTED, "governance/risk.classify_risk_category + requires_confirmation（仅 operate 需确认门）", "补齐实现：整理/建议/实际操作三分类"),
        ("F26.2", STATUS_IMPLEMENTED, "domain/execution REVOKED/REJECTED/EXPIRED", "保留复用"),
        ("F26.3", STATUS_IMPLEMENTED, "isolation/policy.CapabilityBroker 能力门禁", "保留复用"),
        ("F29.1", STATUS_IMPLEMENTED, "domain/connector.ConnectorManifest 能力/输入/输出/权限", "保留复用"),
        ("F29.2", STATUS_IMPLEMENTED, "invoker.invoke_by_capability + execute 端点 executor=capability：执行时只声明能力，由注册表挑选连接器；未命中如实 404，不换渠道", "补齐实现：按能力执行成为真实业务路径"),
        ("F29.3", STATUS_IMPLEMENTED, "connectors/writeback.py + api/routers/execution 执行后回写证据与决策事实", "补齐实现：结果回写证据/决策/复盘"),
        ("F29.4", STATUS_IMPLEMENTED, "invoker.py 确认门/幂等/超时重试/防重复", "保留复用"),
        ("F29.5", STATUS_IMPLEMENTED, "invoker.py compensate 撤回；不可撤回如实说明", "保留复用"),
        # ── 八、自动关注、自动重新考虑 ──
        ("F30.1", STATUS_IMPLEMENTED, "automation/triggers.py 定时+多类触发", "保留复用"),
        ("F30.2", STATUS_IMPLEMENTED, "automation/triggers.assess_impact（re_evaluate/pause_plan/notify_only）+ pause_plan 真暂停", "补齐实现：影响判断与暂停"),
        ("F30.3", STATUS_IMPLEMENTED, "domain/automation.approval_queue 待确认", "保留复用"),
        ("F30.4", STATUS_IMPLEMENTED, "automation.py pause/resume/runs 持久化", "保留复用"),
        ("F30.5", STATUS_IMPLEMENTED, "api/app.py:487 _notify_channel 注入 AutomationScheduler；triggers.py 只记 notifier_called，不声称 delivered", "补齐实现：通知器不再恒 unavailable"),
        # ── 九、底层能力 ──
        ("F31.1", STATUS_IMPLEMENTED, "models/capabilities.py 13 能力；router.py 多维选", "保留复用"),
        ("F31.2", STATUS_IMPLEMENTED, "models/router.py 费用/速度/隐私/预算过滤", "保留复用"),
        ("F31.3", STATUS_IMPLEMENTED, "models/roles.ModelRoleRegistry.snapshot（全角色+missing 列名）+ app.state.role_registry", "补齐实现：全角色命名绑定"),
        ("F31.4", STATUS_IMPLEMENTED, "models/factory.py 自定义 base_url/protocol/local", "保留复用"),
        ("F31.5", STATUS_IMPLEMENTED, "models/gateway.py degraded+provider=rule 不冒充实答", "保留复用"),
        ("F32.1", STATUS_IMPLEMENTED, "context/manager.py 按 query 装配预算", "保留复用"),
        ("F32.2", STATUS_IMPLEMENTED, "models/gateway.py _cache_key 缓存复用", "保留复用"),
        ("F32.3", STATUS_IMPLEMENTED, "models/retry.partial_retry_plan + POST /api/client/tasks/{id}/retry", "补齐实现：只重试失败段"),
        ("F32.4", STATUS_IMPLEMENTED, "governance/budget.snapshot/guard/degrade_notice + submit 降级与超限阻断", "补齐实现：预算三段策略"),
        ("F34.1", STATUS_IMPLEMENTED, "api/routers/* 覆盖项目到复盘全链路", "保留复用"),
        ("F34.2", STATUS_IMPLEMENTED, "client.py/client_jobs.py 真实进度与失败原因", "保留复用"),
        ("F34.3", STATUS_IMPLEMENTED, "api/hosted.py 装配 ExtensionRegistry（model/connector/executor/parser/rule/role 六类）+ GET /api/client/framework 只读展示", "补齐实现：已绑定与仅预留分开登记并对外可查"),
        ("F34.4", STATUS_IMPLEMENTED, "core/versioning.py + /schemas 兼容", "保留复用"),
        ("F35.1", STATUS_IMPLEMENTED, "storage/{base,factory,sqlite,mysql}.py 可换实现", "保留复用"),
        ("F35.2", STATUS_IMPLEMENTED, "ops/backup.py db+objects 全量；data.py restore", "保留复用"),
        ("F35.3", STATUS_IMPLEMENTED, "api/routers/projects.py DELETE 返回 notice.retained（备份/审计/审议留痕）", "补齐实现：删除即告知保留范围"),
        ("F35.4", STATUS_IMPLEMENTED, "isolation/region.py 区域/数据范围", "保留复用"),
        ("F35.5", STATUS_EXTERNAL, "finetune/{dataset,formats,jobs}.py 不自动生效", "登记待启用：真实训练后才称微调"),
        # ── 入网 / 多语言 / 地区 ──
        ("N10.1", STATUS_IMPLEMENTED, "enrollment/service.py 申请绑定 capabilities", "保留复用"),
        ("N10.2", STATUS_IMPLEMENTED, "enrollment/service.py approve/revoke/restore/rotate-key", "保留复用"),
        ("N10.3", STATUS_IMPLEMENTED, "auth/identities.py SCOPE_*；api/deps.py 权限分层", "保留复用"),
        ("N10.4", STATUS_IMPLEMENTED, "domain/device.CredentialStatus 明确状态", "保留复用"),
        ("N11.1", STATUS_IMPLEMENTED, "i18n/locales.py 四语言；frontend/i18n.js 四语言", "保留复用"),
        ("N11.2", STATUS_IMPLEMENTED, "i18n/catalog.py 错误/风险/决策/确认四语言", "保留复用"),
        ("N11.3", STATUS_IMPLEMENTED, "i18n/factlock.py 事实锚点/指纹/跨语言比对 + GET /decisions/{id}/factlock", "补齐实现：跨语言事实锁"),
        ("N12.1", STATUS_IMPLEMENTED, "isolation/region.py RegionResolver + RegionalModelRouter", "保留复用"),
        ("N12.2", STATUS_IMPLEMENTED, "region.py unknown 不猜；IP 只是路由参考非身份", "保留复用"),
        ("N12.3", STATUS_EXTERNAL, "models/gateway.py 真实链未经 RegionalModelRouter", "登记待启用：需改真实调用链,本轮不动主链"),
    ]
    rows = tuple(FeatureRow(*r) for r in raw)
    for r in rows:
        assert r.status in VALID_STATUSES, f"{r.fid} 非法状态 {r.status}"
    return rows


FEATURE_MATRIX: tuple[FeatureRow, ...] = _rows()

_BY_ID: dict[str, FeatureRow] = {r.fid: r for r in FEATURE_MATRIX}
assert len(_BY_ID) == len(FEATURE_MATRIX), "F/N 小条目编号重复"


def feature(fid: str) -> FeatureRow | None:
    return _BY_ID.get(fid)


def features_by_status(status: str) -> list[FeatureRow]:
    return [r for r in FEATURE_MATRIX if r.status == status]


def coverage_summary() -> dict:
    """返回逐状态计数 + 顶层 F/N 编号覆盖情况（供接口/文档消费）。"""
    counts = {s: len(features_by_status(s)) for s in (
        STATUS_IMPLEMENTED, STATUS_PARTIAL, STATUS_RESERVED, STATUS_EXTERNAL, STATUS_MISSING)}
    titles = sorted({r.fid.split(".")[0] for r in FEATURE_MATRIX})
    return {
        "total_items": len(FEATURE_MATRIX),
        "total_titles": len(titles),
        "titles": titles,
        "by_status": counts,
        "honest_note": (
            "接口存在不等于功能完成；Mock/规则结果不等于真实模型；"
            "外部依赖未启用项保留登记，不删除长期需求。"
        ),
    }
