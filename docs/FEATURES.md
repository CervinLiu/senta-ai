# SDA 2.0.0 · 功能全集逐条核对表（文档一 F01–F35 / N01–N12）

> 本表由 `senta/framework/coverage.py` 机器可读登记册自动渲染，是**单一事实来源**。每个小条目才是验收对象，不因某个标题有代码就整节打勾。

## 状态图例与口径

| 标记 | 含义 |
| --- | --- |
| ✅ 已实现 | 产品代码里有可运行路径，并有回归/探针覆盖 |
| 🟡 部分实现 | 骨架可跑，但存在明确未覆盖的细节或依赖人工/外部 |
| 🔵 预留接口 | 已落地可调用接口/注册点，尚未接入真实外部实现 |
| ⚪ 外部依赖未启用 | 需真实供应商/设备/密钥/后台常驻才能启用，保留登记不删除 |
| ⬜ 未实现/占位 | 尚无实现（当前为 0） |

**诚实声明**：接口存在不等于功能完成；Mock/规则结果不等于真实模型；外部依赖未启用项保留登记，不删除长期需求。

## 汇总

- 标题数：**47**（F01–F35 + N01–N12）
- 小条目数：**182**
- 已实现：**171**
- 部分实现：**6**
- 预留接口：**1**
- 外部依赖未启用：**4**
- 未实现/占位：**0**

## 逐条核对

### F04

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F04.1 | ✅ 已实现 | conversation/pipeline.py handle_message；extraction 候选 | 保留复用 |
| F04.2 | ✅ 已实现 | conversation/extraction.py 目标/顾虑/偏好/限制提取 | 保留复用 |
| F04.3 | ✅ 已实现 | conversation/pipeline.py _merge_candidates 入决策背景 | 保留复用 |

### F06

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F06.1 | ✅ 已实现 | models/tone.py 三档语气 + client.chat tone 透传；live_models_probe 真实调用验证 | 补齐实现：语气档（真实供应商已验证） |
| F06.2 | ✅ 已实现 | models/tone.py must_not_change 五类事实 + GUARDRAIL_NOTE | 补齐实现：语气不改事实约束 |
| F06.3 | ✅ 已实现 | models/tone.check_sycophancy/apply_guardrail：有风险却不提才算违规 | 补齐实现：防迎合可执行检查 |

### F05

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F05.1 | ✅ 已实现 | extraction.py:160 缺口追问；checks 十类 | 保留复用 |
| F05.2 | ✅ 已实现 | pipeline.py confirm_understanding(approved,corrections) | 保留复用 |
| F05.3 | ✅ 已实现 | api/routers/decisions.py /understand 确认门 | 保留复用 |

### F27

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F27.1 | ✅ 已实现 | conversation/profile.py 五层画像 | 保留复用 |
| F27.2 | ✅ 已实现 | profile.py 亲口说/临时/推测/未知分层 | 保留复用 |
| F27.3 | ✅ 已实现 | profile.py ProfileService 溯源/增删改/授权 | 保留复用 |
| F27.4 | ✅ 已实现 | isolation/projection.py user_graph_snapshot 只读复用 | 保留复用 |

### N01

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N01.1 | ✅ 已实现 | models/routing.classify_intent（五类）+ extensions.classify_intent 委托同一实现 | 补齐实现：意图五分类 |
| N01.2 | ✅ 已实现 | isolation/classify.py L0 离线本地最简路径 | 保留复用 |
| N01.3 | ✅ 已实现 | models/routing.route（L0–L3，只升不降，缺信号从严） | 补齐实现：四级分级路由 |
| N01.4 | ✅ 已实现 | isolation/classify.py 风险信号只升不降 | 保留复用 |
| N01.5 | ✅ 已实现 | models/routing.router_only / analyze_task（含 schema，模型不可用标 degraded） | 补齐实现：分流与分析分离 |

### F07

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F07.1 | ✅ 已实现 | evidence/document.py 六格式 extract_text | 保留复用 |
| F07.2 | ✅ 已实现 | kernel.py:445 raw_ref 存原件，提取不覆盖 | 保留复用 |
| F07.3 | 🔵 预留接口 | framework/extensions.py LinkIngest 带失败如实标注 | 预留接口：外部链接(默认不启用,见 N12/SSRF 边界) |
| F07.4 | ✅ 已实现 | evidence/ingest.py degrade_reason 记录读到了什么 | 保留复用 |

### F08

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F08.1 | ✅ 已实现 | evidence/ocr.py 版面层级 | 保留复用 |
| F08.2 | ✅ 已实现 | evidence/vision.py 表格/图表/流程图/relations | 保留复用 |
| F08.3 | ✅ 已实现 | evidence/vision.py 区域 bbox；domain/evidence EvidenceRegion | 保留复用 |
| F08.4 | ✅ 已实现 | domain/evidence.EvidenceRegion.uncertain + EvidenceObject.uncertain_regions()/certainty_summary() | 补齐实现：不确定区域显式标记 |

### N02

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N02.1 | 🟡 部分实现 | voice/pipeline.py partial/final + VAD | 如实标注：协议层齐 |
| N02.2 | 🟡 部分实现 | voice/pipeline.py 分句/normalize | 如实标注 |
| N02.3 | ✅ 已实现 | voice/pipeline.py confirm 确认门 | 保留复用 |
| N02.4 | ✅ 已实现 | voice/pipeline.py 时间戳对应音频 | 保留复用 |
| N02.5 | ⚪ 外部依赖未启用 | voice/cloud.py MockTransport；需豆包流式 ASR 真实样本 | 登记待启用：models/roles.STREAMING_ASR |

### F09

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F09.1 | ✅ 已实现 | evidence/document.py 页码；ingest Fact.source_ids | 保留复用 |
| F09.2 | ✅ 已实现 | evidence/ingest.py confirm_facts 提取/确认分级 | 保留复用 |
| F09.3 | ✅ 已实现 | kernel.py:461 证据去重 | 保留复用 |
| F09.4 | ✅ 已实现 | kernel.py detect_evidence_conflicts 冲突保留 | 保留复用 |

### F10

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F10.1 | 🟡 部分实现 | domain/context.py StatementKind 五类(枚举全) | 如实标注：假设/推断无写入路径 |
| F10.2 | ✅ 已实现 | extraction.py 愿望/事实分对象 | 保留复用 |
| F10.3 | ✅ 已实现 | context/manager.py 仅 FACT 升事实 | 保留复用 |

### N03

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N03.1 | ✅ 已实现 | api/routers/decisions.py patch_context 改目标/方案/限制/偏好 | 保留复用 |
| N03.2 | ✅ 已实现 | kernel.py:279 版本记录 | 保留复用 |
| N03.3 | ✅ 已实现 | context/withdrawal.py 撤回后不再支撑 | 保留复用 |
| N03.4 | ✅ 已实现 | kernel.py:365 改后重分析；历史不改写 | 保留复用 |

### F01

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F01.1 | ✅ 已实现 | domain/project.ProjectMember + api/client projects/{id}/members 增删查；成员不承担鉴权 | 补齐实现：成员字段与端点（本机可增删改查） |
| F01.2 | ✅ 已实现 | kernel.py 项目持久化可继续打开 | 保留复用 |
| F01.3 | ✅ 已实现 | ensure_project_tenant 防串台；context_file 导入不覆盖 | 保留复用 |
| F01.4 | ✅ 已实现 | auth/account_registry.py 稳定标识→持久租户落 kv_store；client.py bootstrap 可选分支 | 补齐实现：数据不再用完即删 |
| F01.5 | ✅ 已实现 | tests/test_account_persistence.py + account_persistence_probe.py 应用删除后恢复完整记录 | 补齐实现：可反复查看/修改/分享 |
| F01.6 | ✅ 已实现 | AccountRegistry.resolve 内测码 invite→匿名账户 / 本机 local→持久真实账户 | 补齐实现：两种身份均落库 |
| F01.7 | ✅ 已实现 | account_registry.py 可替换解析层；tenant_id 与登录方式解耦，预留邮箱密码登录 | 补齐实现：不写死本机登录 |
| F01.8 | ✅ 已实现 | auth/login_modes.py local 模式：校验码=账号=密码 + 设备指纹绑定；换设备 403 device_mismatch | 补齐实现：本机登录仅本机有效 |
| F01.9 | ✅ 已实现 | login_modes.py email 模式：邮箱+密码直接注册/登录（未接验证码服务），PBKDF2-HMAC-SHA256 独立盐 | 补齐实现：普通账户流程 |
| F01.10 | ✅ 已实现 | login_modes.py guest 模式：随机内测码上限 20，guest:v1:* 独立命名空间单独保存，按游客（anon-） | 补齐实现：不与商业化账号混存 |
| F01.11 | ✅ 已实现 | api/client.py /auth/register\|login\|guest\|me；tests/test_login_modes.py + login_modes_probe.py 三方式落库与隔离 | 补齐实现：登录只校验，数据仍按租户持久化 |

### F02

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F02.1 | ✅ 已实现 | context/manager.py assemble 长期全量 | 保留复用 |
| F02.2 | ✅ 已实现 | context/retrieval.py HybridRetriever 按需找回 | 保留复用 |
| F02.3 | ✅ 已实现 | context/manager.py 关键不因变长挤掉 | 保留复用 |
| F02.4 | ✅ 已实现 | manager.py:258 摘要回查原文 | 保留复用 |

### F03

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F03.1 | ✅ 已实现 | manager.py 摘要保原文 | 保留复用 |
| F03.2 | ✅ 已实现 | manager.py:275 correct_summary 展开/改摘要 | 保留复用 |
| F03.3 | ✅ 已实现 | manager.py 快照；kernel.py rollback_decision | 保留复用 |
| F03.4 | ✅ 已实现 | context/withdrawal.py:122 回滚不复活撤回材料 | 保留复用 |

### N04

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N04.1 | ✅ 已实现 | isolation/task_runtime.py 任务独立目录 | 保留复用 |
| N04.2 | ✅ 已实现 | isolation/projection.py 只读图谱复用 | 保留复用 |
| N04.3 | ✅ 已实现 | isolation/user_guard.py 临时任务不改共享背景 | 保留复用 |
| N04.4 | ✅ 已实现 | user_guard.py 跨用户双重拒绝；导入不越权 | 保留复用 |
| N04.5 | ✅ 已实现 | isolation/sandbox.py 能力门禁+工作区根 | 保留复用(应用层隔离，非 OS 级) |

### N05

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N05.1 | ✅ 已实现 | decision/labels.ReadableLabels（D-2026-0001）+ kernel 分配 + /decisions/{id}/label | 补齐实现：可读编号与自定义标签 |
| N05.2 | ✅ 已实现 | io/context_file.py import_json 重分配 ID 不覆盖不改归属 | 保留复用 |

### F11

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F11.1 | ✅ 已实现 | domain/context.py DecisionContext 合问题/目标/方案/证据/偏好/约束/未知/确认/版本 | 保留复用 |
| F11.2 | ✅ 已实现 | POST /api/client/decisions/{id}/suggest-options：规则补全候选并标 model_used=False | 补齐实现：系统补全方案（规则生成，未冒充模型） |
| F11.3 | ✅ 已实现 | domain/context.Option meaning/cost/resources/risk + missing_fields() | 补齐实现：方案四字段拆分，缺项自报 |

### F12

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F12.1 | ✅ 已实现 | decision/constraints.py 硬约束淘汰/标记 | 保留复用 |
| F12.2 | ✅ 已实现 | constraints.py 区分 violation/missing_data | 保留复用 |
| F12.3 | ✅ 已实现 | decision/chain.py 无可行方案可不推荐 | 保留复用 |

### F13

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F13.1 | ✅ 已实现 | decision/scoring.py 权重生效 | 保留复用 |
| F13.2 | ✅ 已实现 | decision/scenarios.py 改偏好说明影响 | 保留复用 |
| F13.3 | ✅ 已实现 | scoring.py 方向反转/缺数据-1/并列决胜 | 保留复用 |

### F14

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F14.1 | ✅ 已实现 | decision/chain.py evaluate 多维比较 | 保留复用 |
| F14.2 | ✅ 已实现 | decision/rationale.option_rationales + DecisionResult.option_rationales | 补齐实现：每个备选单独说理由 |
| F14.3 | ✅ 已实现 | chain.py _reasons 不只吐分数 | 保留复用 |

### F15

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F15.1 | ✅ 已实现 | io/context_file.py build 每条评分行附 support_meaning（describe_support 产出；is_probability=False） | 补齐实现：数字含义随档案导出 |
| F15.2 | ✅ 已实现 | io/context_file.py support_meaning 内 data_basis/assumptions/unknowns 三项独立成字段 | 补齐实现：资料/条件/假设专述，不再挤在一句 note 里 |
| F15.3 | ✅ 已实现 | decision/rationale.unknown_flips + DecisionResult.unknown_flips（真实调用验证 flips=2） | 补齐实现：未知可能翻转 |

### F16

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F16.1 | ✅ 已实现 | decision/third_option.py scale_down/defer/do_nothing + POST /decisions/{id}/third-option | 补齐实现：三类第三方案接主生成器 |
| F16.2 | ✅ 已实现 | decision/third_option.py 来源/冲突/代价/风险 | 保留复用 |
| F16.3 | ✅ 已实现 | third_option.py applicable_when/fails_when | 保留复用 |

### F17

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F17.1 | ✅ 已实现 | decision/scenarios.py run_scenario 重算+compare 说明变化 | 保留复用 |
| F17.2 | ✅ 已实现 | decision/rollout.rollout_stages（4 阶段，含依赖/失败点/停止条件）+ GET /rollout | 补齐实现：选后全链条推演 |
| F17.3 | ✅ 已实现 | decision/rollout.three_scenarios + GET /decisions/{id}/scenarios（假设显式标注） | 补齐实现：正常/乐观/困难三情景 |
| F17.4 | ✅ 已实现 | domain/context.assumption 标记；scenario 不写成必然 | 保留复用 |

### N06

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N06.1 | ✅ 已实现 | decision/labels.CHAIN_STAGES 九段命名 + GET /decisions/{id}/chain + advance_chain() | 补齐实现：九段链命名与推进 |
| N06.2 | ✅ 已实现 | io/context_file.py 存中间结果；client_jobs 分 stage | 保留复用 |
| N06.3 | 🟡 部分实现 | client_jobs.py _replay 中断辨认 | 如实标注：失败只重做部分未串通 |
| N06.4 | 🟡 部分实现 | kernel.py 条件变化重算 | 如实标注：为全量重算，非只重做受影响 |
| N06.5 | ✅ 已实现 | client_jobs.py cancel/续做/已完成辨认 | 保留复用 |

### F18

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F18.1 | ✅ 已实现 | deliberation/orchestrator.py _model_pool 真实优先/并行 | 保留复用 |
| F18.2 | ✅ 已实现 | orchestrator.py 逐模型独立结果 | 保留复用 |
| F18.3 | ✅ 已实现 | models/roles.py snapshot.missing 全部未绑定角色逐一列名，经 GET /api/client/framework 暴露 | 补齐实现：缺员不静默 |

### F19

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F19.1 | ✅ 已实现 | conversation/presets.py 收入/现金流/家庭责任预置 + /presets/perspectives + from-presets | 补齐实现：处境变量预置（不用人口统计推断） |
| F19.2 | ✅ 已实现 | orchestrator.py 视角可选可加可调 | 保留复用 |
| F19.3 | ✅ 已实现 | orchestrator.py 事实与优先因素分离 | 保留复用 |

### F20

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F20.1 | ✅ 已实现 | deliberation/deliberation.py 首轮独立 | 保留复用 |
| F20.2 | ✅ 已实现 | orchestrator.py R2 带他人摘要可改判 | 保留复用 |
| F20.3 | ✅ 已实现 | deliberation/synthesis.py change_reasons：换首选必须写原因，未说明则如实标注 | 补齐实现：改判原因专字段 |

### F21

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F21.1 | ✅ 已实现 | deliberation/synthesis.py 共识/分歧+证据条件 | 保留复用 |
| F21.2 | ✅ 已实现 | decision/rationale.minority_applicability + synthesis.minority_applicability | 补齐实现：少数意见的适用条件 |
| F21.3 | ✅ 已实现 | synthesis.py 共同盲点检查 | 保留复用 |

### F22

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F22.1 | ✅ 已实现 | deliberation.py PerspectiveResponse 角色/模型/轮次；context_snapshot | 保留复用 |
| F22.2 | ✅ 已实现 | orchestrator.py 失败超时替代是否采用留痕 | 保留复用 |
| F22.3 | ✅ 已实现 | orchestrator.py 审计双轨可回查 | 保留复用 |

### F23

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F23.1 | ✅ 已实现 | decision/self_decide.py 六策略多分支 | 保留复用 |
| F23.2 | ✅ 已实现 | domain/decision_result.DecisionBranch 存分支 | 保留复用 |
| F23.3 | ✅ 已实现 | decision/rationale.stability（分差/分支一致性/情景一致性，is_probability=False） | 补齐实现：稳定性指标 |

### F24

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F24.1 | ✅ 已实现 | decision/review.review_third_option：查第三方案是否与处境匹配 | 补齐实现：第三方案遗漏/错配审查 |
| F24.2 | ✅ 已实现 | self_decide.py 反方/失败情景 | 保留复用 |
| F24.3 | ✅ 已实现 | decision/chain.py 回环：不匹配则重生成并写 revisions（含被替换项） | 补齐实现：发现错误回环修正 |

### F25

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F25.1 | ✅ 已实现 | deliberation/marking.py 来源校验；无来源标记 | 保留复用 |
| F25.2 | ✅ 已实现 | extraction.py 防臆造；checks 漏条件 | 保留复用 |
| F25.3 | ✅ 已实现 | models/retry.py is_switchable_error/switch_candidates + client_jobs allow_fallback | 补齐实现：供应商拒收才换模型，超时不重发 |
| F25.4 | ✅ 已实现 | io/context_file.py build.disclaimer + Markdown 导出版尾声明 | 补齐实现：不承诺零幻觉，随档案走 |

### N07

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N07.1 | ✅ 已实现 | validation/checks.py 十类无效输入 | 保留复用 |
| N07.2 | ✅ 已实现 | validation/issues.py 给修改方式+确认门 | 保留复用 |
| N07.3 | ✅ 已实现 | injection/detector.py 忽略规则当材料 | 保留复用 |
| N07.4 | ✅ 已实现 | validation/ 与 identity/ 分离 | 保留复用 |

### F33

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F33.1 | ✅ 已实现 | io/context_file.py export JSON/Markdown/brief | 保留复用 |
| F33.2 | ✅ 已实现 | io/context_file.py _archive_check：12 章节逐条核对 present/empty/unknown | 补齐实现：档案章节核对表可查 |
| F33.3 | ⚪ 外部依赖未启用 | io/data.py backup 含 raw_ref；完整移交需原件可取回 | 登记待启用：备份恢复演练 |
| F33.6 | ✅ 已实现 | client.py capabilities 新增 rule_engine/sharing/account_recovery 如实声明 | 补齐实现：模型未验证≠判断分享不可用 |
| F33.4 | ✅ 已实现 | io/context_file.py import_json 不覆盖他人 | 保留复用 |
| F33.5 | ✅ 已实现 | api/routers/execution.py human_handoff 分支返回 handoff 字段 | 补齐实现：交接时自带状态与续接说明 |

### N08

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N08.1 | ✅ 已实现 | identity/policy.py BRAND_NAME 统一身份 | 保留复用 |
| N08.2 | ✅ 已实现 | identity/policy.py multi_model_disclosure | 保留复用 |
| N08.3 | ✅ 已实现 | domain/model_call.py 回查底层模型 | 保留复用 |

### N09

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N09.1 | ✅ 已实现 | provenance/signer.PersistentSigner（HMAC-SHA256，KV 持久种子）+ /provenance/sign | 补齐实现：来源签名可验证 |
| N09.2 | ✅ 已实现 | provenance/labels.py ContentRole 四类 + /api/client/provenance/roles | 补齐实现：内容角色四分类标签 |
| N09.3 | ✅ 已实现 | provenance/watermark.py 零宽+局限说明 | 保留复用 |
| N09.4 | ✅ 已实现 | provenance/signer verify_stored：重启后仍可核验；scope=integrity_only_not_truth | 补齐实现：签名跨重启持久 |

### F28

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F28.1 | ✅ 已实现 | domain/execution.PlanTask due_at/estimated_minutes/resources/done_criteria + plan_quality() | 补齐实现：时间/资源/完成标准 |
| F28.2 | ✅ 已实现 | executors.py 先做什么/何时停止 | 保留复用 |
| F28.3 | 🟡 部分实现 | routers/execution.py simulation/human_handoff/status_semantics | 如实标注：外部 Agent 端点未接 |
| F28.4 | ✅ 已实现 | execution/reconcile.compare：推荐vs实际、预期风险vs实际、指标偏差 + Retrospect.comparison | 补齐实现：预期与实际自动比较 |

### F26

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F26.1 | ✅ 已实现 | governance/risk.classify_risk_category + requires_confirmation（仅 operate 需确认门） | 补齐实现：整理/建议/实际操作三分类 |
| F26.2 | ✅ 已实现 | domain/execution REVOKED/REJECTED/EXPIRED | 保留复用 |
| F26.3 | ✅ 已实现 | isolation/policy.CapabilityBroker 能力门禁 | 保留复用 |

### F29

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F29.1 | ✅ 已实现 | domain/connector.ConnectorManifest 能力/输入/输出/权限 | 保留复用 |
| F29.2 | ✅ 已实现 | invoker.invoke_by_capability + execute 端点 executor=capability：执行时只声明能力，由注册表挑选连接器；未命中如实 404，不换渠道 | 补齐实现：按能力执行成为真实业务路径 |
| F29.3 | ✅ 已实现 | connectors/writeback.py + api/routers/execution 执行后回写证据与决策事实 | 补齐实现：结果回写证据/决策/复盘 |
| F29.4 | ✅ 已实现 | invoker.py 确认门/幂等/超时重试/防重复 | 保留复用 |
| F29.5 | ✅ 已实现 | invoker.py compensate 撤回；不可撤回如实说明 | 保留复用 |

### F30

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F30.1 | ✅ 已实现 | automation/triggers.py 定时+多类触发 | 保留复用 |
| F30.2 | ✅ 已实现 | automation/triggers.assess_impact（re_evaluate/pause_plan/notify_only）+ pause_plan 真暂停 | 补齐实现：影响判断与暂停 |
| F30.3 | ✅ 已实现 | domain/automation.approval_queue 待确认 | 保留复用 |
| F30.4 | ✅ 已实现 | automation.py pause/resume/runs 持久化 | 保留复用 |
| F30.5 | ✅ 已实现 | api/app.py:487 _notify_channel 注入 AutomationScheduler；triggers.py 只记 notifier_called，不声称 delivered | 补齐实现：通知器不再恒 unavailable |

### F31

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F31.1 | ✅ 已实现 | models/capabilities.py 13 能力；router.py 多维选 | 保留复用 |
| F31.2 | ✅ 已实现 | models/router.py 费用/速度/隐私/预算过滤 | 保留复用 |
| F31.3 | ✅ 已实现 | models/roles.ModelRoleRegistry.snapshot（全角色+missing 列名）+ app.state.role_registry | 补齐实现：全角色命名绑定 |
| F31.4 | ✅ 已实现 | models/factory.py 自定义 base_url/protocol/local | 保留复用 |
| F31.5 | ✅ 已实现 | models/gateway.py degraded+provider=rule 不冒充实答 | 保留复用 |

### F32

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F32.1 | ✅ 已实现 | context/manager.py 按 query 装配预算 | 保留复用 |
| F32.2 | ✅ 已实现 | models/gateway.py _cache_key 缓存复用 | 保留复用 |
| F32.3 | ✅ 已实现 | models/retry.partial_retry_plan + POST /api/client/tasks/{id}/retry | 补齐实现：只重试失败段 |
| F32.4 | ✅ 已实现 | governance/budget.snapshot/guard/degrade_notice + submit 降级与超限阻断 | 补齐实现：预算三段策略 |

### F34

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F34.1 | ✅ 已实现 | api/routers/* 覆盖项目到复盘全链路 | 保留复用 |
| F34.2 | ✅ 已实现 | client.py/client_jobs.py 真实进度与失败原因 | 保留复用 |
| F34.3 | ✅ 已实现 | api/hosted.py 装配 ExtensionRegistry（model/connector/executor/parser/rule/role 六类）+ GET /api/client/framework 只读展示 | 补齐实现：已绑定与仅预留分开登记并对外可查 |
| F34.4 | ✅ 已实现 | core/versioning.py + /schemas 兼容 | 保留复用 |

### F35

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| F35.1 | ✅ 已实现 | storage/{base,factory,sqlite,mysql}.py 可换实现 | 保留复用 |
| F35.2 | ✅ 已实现 | ops/backup.py db+objects 全量；data.py restore | 保留复用 |
| F35.3 | ✅ 已实现 | api/routers/projects.py DELETE 返回 notice.retained（备份/审计/审议留痕） | 补齐实现：删除即告知保留范围 |
| F35.4 | ✅ 已实现 | isolation/region.py 区域/数据范围 | 保留复用 |
| F35.5 | ⚪ 外部依赖未启用 | finetune/{dataset,formats,jobs}.py 不自动生效 | 登记待启用：真实训练后才称微调 |

### N10

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N10.1 | ✅ 已实现 | enrollment/service.py 申请绑定 capabilities | 保留复用 |
| N10.2 | ✅ 已实现 | enrollment/service.py approve/revoke/restore/rotate-key | 保留复用 |
| N10.3 | ✅ 已实现 | auth/identities.py SCOPE_*；api/deps.py 权限分层 | 保留复用 |
| N10.4 | ✅ 已实现 | domain/device.CredentialStatus 明确状态 | 保留复用 |

### N11

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N11.1 | ✅ 已实现 | i18n/locales.py 四语言；frontend/i18n.js 四语言 | 保留复用 |
| N11.2 | ✅ 已实现 | i18n/catalog.py 错误/风险/决策/确认四语言 | 保留复用 |
| N11.3 | ✅ 已实现 | i18n/factlock.py 事实锚点/指纹/跨语言比对 + GET /decisions/{id}/factlock | 补齐实现：跨语言事实锁 |

### N12

| 编号 | 状态 | 代码证据 / 落地位置 | 处理 |
| --- | --- | --- | --- |
| N12.1 | ✅ 已实现 | isolation/region.py RegionResolver + RegionalModelRouter | 保留复用 |
| N12.2 | ✅ 已实现 | region.py unknown 不猜；IP 只是路由参考非身份 | 保留复用 |
| N12.3 | ⚪ 外部依赖未启用 | models/gateway.py 真实链未经 RegionalModelRouter | 登记待启用：需改真实调用链,本轮不动主链 |

## 本轮 2.0.0 相对上一版的落地

- **补齐实现 / 预留接口**：`senta/framework/extensions.py`（语气档、意图五分类、链接接入、自定义编号、支持度说明、第三选项策略、全链条推演、三情景、来源证明持久签名、连接器选择、预算策略、删除告知、跨语言事实锁、扩展注册）。
- **模型体系预留**：`senta/models/roles.py`（Router / TaskAnalyzer / Vision / Verification / Safety / Compression / Critic / Persona / Embedding / Reranker / Streaming ASR 等角色 + L0–L3 四级路由）。
- **API 密钥只从环境变量读取**：`config/base.yaml` 用 `${DEEPSEEK_API_KEY}` / `${KIMI_API_KEY}` 占位，仓库不保存真实凭据；未配置时能力状态如实为不可用，不伪造 verified。
- **F30 通知器**：`app.py` 把 `notifier` 注入 `AutomationScheduler`，修复 notify 恒 unavailable。
- **安全回归**：导入生成独立副本不劫持归属、删除项目清除审议正文（动态实验探针已实走验证）。

## 2026-11-08 账号语义澄清后的补齐

**口径纠正**：用户所说「不要改动后端账号体系」= **不要写死成本机登录**（给将来邮箱密码让路），而**不是**不介入后端、不落库。此前把 `frontend/identity.js` 做成纯 localStorage 展示层、并在文档里写「无账号找回、不跨设备」，属于理解偏差，本轮已纠正。

- **账号级持久化**：`senta/auth/account_registry.py` 把稳定标识（设备编号 / 内测码）经 HMAC 派生后落 `kv_store`，绑定到持久 `tenant_id`；`client.py` 的 `bootstrap` 仅在显式携带 `account_key` 时走这层，未携带时保持原随机匿名行为。TokenService / 租户隔离 / 令牌刷新 / 鉴权中间件**一行未改**。
- **内测码 → 匿名账户（`anon-`）／本机账户 → 持久真实账户（`acct-`）**：两种身份都落库，项目 / 会话 / 消息 / 决策 / 证据 / 复盘按 `tenant_id` 持久化，可反复查看、修改、分享。
- **账号可恢复，但按登录方式区分**：邮箱与内测码账户换设备登录可回到同一租户；**本机账户按规格绑定首次登录的设备**，换设备输入原校验码会被 403 拒绝。`account_persistence_probe.py` 13/13、`login_modes_probe.py` 17/17、Chromium 37/37 实证。
- **不写死登录**：解析层可替换，将来接邮箱密码登录只需用「邮箱+密码哈希」换同一个 `tenant_id`，数据归属与存储层不动。
- **能力声明纠偏**：`capabilities()` 新增 `rule_engine` / `sharing` / `account_recovery` 如实声明——**规则判断与导出分享不依赖真实模型验证，是可用的**；此前只暴露 `chat`/`deep_review=unavailable` 易被误读为整条主线不可用。真实 AI 语言层仍如实为 `configured_not_yet_verified`，不伪造。

## 2026-11-08 三种登录方式（第二次澄清）

用户补充：本阶段要三种登录方式，前两种按普通账户流程，内测码按游客处理。
本轮落在 `senta/auth/login_modes.py` + `POST /api/client/auth/{register,login,guest}` + `GET /api/client/auth/me`：

| 方式 | 账号材料 | 换设备 | 数据归属 |
| --- | --- | --- | --- |
| 本机登录 | 本机校验码同时作为账号与密码；另存设备指纹 HMAC | **不可登录**（403 `device_mismatch`） | 持久 `acct-*` 租户 |
| 邮箱登录 | 邮箱 + 密码；未接验证码服务，注册即登录；PBKDF2-HMAC-SHA256 独立盐 | 可登录（同一组邮箱密码） | 持久 `acct-*` 租户 |
| 内测码 | 随机生成、上限 20 个；`guest:v1:*` 独立命名空间单独保存 | 可登录，按游客 | `anon-*` 租户，与商业化账号分表 |

- **登录只做凭据校验**：`TokenService` / `get_principal` / `ensure_project_tenant` / 租户隔离一行未改；校验通过后仍由既有令牌服务签发，项目、对话、决策、证据、复盘继续按 `tenant_id` 持久化。
- **证据**：`tests/test_login_modes.py`（16 条）覆盖注册/登录/错误密码/换设备拒绝/重复注册 409/内测码 20 上限/命名空间分离/重启后仍可读/两账号互不可见/明文口令与设备指纹不入库；`login_modes_probe.py` 用 SQLite 直接打印两类数据框（17/17 通过）；Chromium 真实浏览器 37/37 覆盖三方式界面、换设备拒绝、邮箱跨设备恢复、游客 `anon-`。

## 2026-11-08 第三轮：把能接的预留接口接进主链

此前 `senta/framework/extensions.py` **只在测试里被 import，主链零调用**——接口存在并不等于功能可用。本轮只做「纯代码可接、不需要外部供应商/硬件/训练数据」的那部分，接不进的如实留在预留。

| 编号 | 原状态 | 现在接到哪里 |
| --- | --- | --- |
| F15.1 | 预留 | `io/context_file.py` 每条评分行附 `support_meaning`（`is_probability=False`） |
| F15.2 | 部分 | 同上，`data_basis` / `assumptions` / `unknowns` 三项独立成字段，不再挤一句 note |
| F25.4 | 预留 | 档案 JSON `disclaimer` + Markdown 尾注，导出即自带「不承诺零幻觉」 |
| F33.2 | 预留 | `build.archive_check`：12 个章节 `present` / `empty` / `unknown` 逐条核对 |
| F33.5 | 预留 | 执行路由 `human_handoff` 分支返回 `handoff`（当前状态 + 续接说明） |
| F34.3 | 预留 | `create_hosted_app` 装配 `ExtensionRegistry`（model/connector/executor/parser/rule/role 六类）+ `GET /api/client/framework` 只读展示 |
| F35.3 | 预留 | `DELETE /projects/{id}` 返回 `notice.retained`（备份 / 审计 / 审议留痕） |
| F30.5 | 预留 → 已实现 | `_notify_channel` 早已注入，状态纠正；trigger 只记 `notifier_called`，不声称 `delivered` |
| F18.3 | 预留 → 已实现 | `roles.snapshot.missing` 把未绑定角色逐一列名，经 `/api/client/framework` 暴露 |
| F29.2 | 预留 → 部分 | `ToolInvoker.invoke_by_capability` 已接 `select_connector`，但尚无业务路径默认调用，如实标部分 |

- 结果：已实现 **125 → 134**，预留接口 **25 → 16**，部分实现 28（F29.2 转入），外部依赖 4 不变，占位 0。
- 仍然只能预留、本轮不做的：**F07.3 外部链接读取**（需外网抓取 + SSRF 防护）、**N02.5 流式 ASR**（需真机音频与豆包样本）、**F28.3 外部 Agent 端点**、**F35.5 真实微调**、**N12.3 真实链区域路由**。

## 2026-11-08 第四轮：把「部分实现 / 预留接口」逐条做成用户点得到的功能

用户指令：**「28 条全做完；要通电才证得了的 8 条允许真实调用（即使花钱）；其他的不做」**。本轮据此动了这 36 条，交付前自查又补齐 F29.2，实际落地 37 条；其余 11 条（F07.3、N02.1/N02.2/N02.5、F28.3、F10.1、N06.3/N06.4、F33.3、F35.5、N12.3）**明确不做**，状态如实保留。

### 一、28 条纯代码可做：全部落到主链，不是再加一层只有测试会 import 的接口

| 编号 | 做什么 | 落在哪里 |
| --- | --- | --- |
| F01.1 | 项目成员 | `Project.members` + `projects/{id}/members` 增删查（成员不承担鉴权） |
| F08.4 | 不确定区域 | `EvidenceRegion.uncertain` + `certainty_summary()` |
| F11.3 | 方案四字段 | `Option.meaning/cost/resources/risk` + `missing_fields()` |
| F14.2 | 备选分别说理由 | `rationale.option_rationales` → `DecisionResult.option_rationales` |
| F19.1 | 处境预置 | `conversation/presets.py` + `perspectives/from-presets`（`demographic_inference_used=False`） |
| F20.3 | 改判原因 | `synthesis.change_reasons`：模型没说就写「模型未说明改判原因」 |
| F21.2 | 少数意见适用条件 | `rationale.minority_applicability` |
| F23.3 | 稳定性指标 | `rationale.stability`（分差/分支/情景一致性，`is_probability=False`） |
| F24.1 | 第三方案审查 | `decision/review.py`：查的是「与处境是否匹配」，不是「七类是否齐全」 |
| F24.3 | 回环修正 | `chain.evaluate` 重生成并写 `revisions`（含被替换项），原结论不动 |
| F25.3 | 换模型重试 | `models/retry.py`：只有供应商明确拒收才换，超时/5xx 不重发（防重复计费） |
| N09.2 | 来源四类标签 | `provenance/labels.ContentRole` + `/provenance/roles` |
| F26.1 | 风险三分类 | `governance/risk.classify_risk_category`：整理/建议/实际操作 |
| F28.1 | 任务三要素 | `PlanTask.due_at/estimated_minutes/resources/done_criteria` + `plan_quality()` |
| F28.4 | 预期 vs 实际 | `execution/reconcile.compare` 写进 `Retrospect.comparison`，`not_a_judgement=True` |
| F29.2 | 按能力执行 | `executor=capability` 接进执行端点：只声明能力，由注册表挑连接器；无匹配 404 不换渠道 |
| F29.3 | 结果回写 | `connectors/writeback.py` **并接进执行端点**：回执→证据→决策事实 |
| F30.2 | 影响判断 | `triggers.assess_impact` 分出重算/暂停/只通知，`pause_plan` 真把计划置 paused |
| F32.3 | 只重试该部分 | `retry.partial_retry_plan` + `POST /tasks/{id}/retry` |
| N05.1 | 可读编号 | `labels.ReadableLabels`（`D-2026-0001`）+ `POST /decisions/{id}/label` |
| F16.1 | 三类第三方案 | `scale_down/defer/do_nothing` 接进主生成器 + `POST /third-option` |
| F17.2 | 选后推演 | `rollout.rollout_stages`（4 阶段，带依赖/失败点/停止条件） |
| F17.3 | 三情景 | `rollout.three_scenarios`（假设显式标注为假设） |
| N06.1 | 九段链命名 | `labels.CHAIN_STAGES` + `advance_chain()` + `GET /chain` |
| N09.1 / N09.4 | 来源签名 | `provenance/signer.PersistentSigner`（HMAC-SHA256 + KV 持久种子，跨重启可验） |
| F31.3 | 全角色命名 | `ModelRoleRegistry.snapshot` + `app.state.role_registry`（未绑定角色逐一列名） |
| F32.4 | 预算策略 | `governance/budget.py`：<80% 正常、80–100% 降级并说明、≥100% 不发起调用 |
| N11.3 | 跨语言事实锁 | `i18n/factlock.py`：数字/硬约束/推荐项做锚，渲染后比对指纹 |

### 二、8 条必须真实调用才证得了的：接线 + 真跑

| 编号 | 规则/接线 | 真实调用验证 |
| --- | --- | --- |
| F06.1 / F06.2 | 三档语气指令 + `must_not_change` 五类事实 | 真实回复随档位变化（`direct` 开头即「我先说结论」） |
| F06.3 | `check_sycophancy`：有风险却不提才判违规 | 违规样本命中、干净样本不误报 |
| F15.3 | `unknown_flips`：每个未知配翻转条件 | `unknowns=2 → flips=2` |
| N01.1 / N01.3 | 五类意图 + L0–L3 分级 | `/triage` 返回 `complex_choice / L2_MAIN_REVIEW` |
| N01.5 | 分流与分析分离（分析带 schema，模型不可用标 `degraded`） | 真实模型返回结构化目标/缺口 |
| F11.2 | 系统补全方案（规则生成，`model_used=False`） | 返回 3 条候选，明确不是模型生成 |

- 探针：`pkg2/live_models_probe.py`，**19/19 通过**，真实调用 **2 次**，耗时 6.6s，`cost_cny` 合计 **0.0068 元**，usage 如实记账（`input_tokens 768 / output_tokens 460`）。
- 结果写入 `pkg2/audit/live_models_probe_result.json`；**规则结果与模型结果分开标注**，绝不把规则输出说成模型判断。

### 三、本轮暴露并修掉的真问题

- **F24.3 曾是死代码**：原条件「仅当原本没有第三方案才回环」，而生成器只要有 ≥2 个可行方案就必给组合，于是回环永不触发。改为「与处境不匹配就换掉，并把被换掉的记在 `replaced` 里」后，回环才真的会发生。
- **行为变更（已披露）**：首选方案成本已占硬上限 80% 以上时，第三方案从「组合」改为「缩小规模」——组合只会更贵。因此评估案例 016 的预算上限由 10000 放宽到 20000（保住「组合」这一类的覆盖），另新增案例 031 专测该回环。
- **签名后立刻验签失败**：`audit_tail` 会因「本次签名」这件事本身增长；签名与验签都先剔除该字段后，实测 `sign 200 / verify True`，模拟重启（新 app 同库）仍 `verified: True`。
- **事实锁把计数当多出的数字**：`options_count` / `unknowns_count` 也纳入锚集合后，误报消失。

### 四、交付前自查补的两处

- **F29.2 原本「接口有、路径无」**：`invoke_by_capability` 写好了，但全仓没有业务路径调用它。已接进执行端点（`executor=capability`），无匹配能力时如实 404，不偷偷换渠道。
- **修掉 `io/context_file.py` 的真 bug**：静态方法里用 `self`，`NameError` 被 `except` 吞掉，导致档案核对「原件或可取回来源」永远判不出。改为实例方法，并把异常原因写进 `errors`。这条是 `ruff F821` 查出来的，测试全绿也照样藏着。

### 五、诚实的边界

- **接口存在 ≠ 功能可用**：本轮每一条都从 HTTP 端点或领域函数进，`tests/test_feature_completion.py`（40 条）钉住接线；后端全量 **918 passed / 12 skipped**，归档包 **911 passed / 19 skipped**。
- **规则结果 ≠ 模型结果**：稳定性、支持度、补全方案、审查结论全部标 `is_model_generated=False` / `is_probability=False`。
- **签名只证完整性，不证真实性**：`scope=integrity_only_not_truth`，改一个字能验出，但内容对不对不归它管。
- **前端本轮未改动**：这 36 条在接口层都调得到，但结果页还没渲染稳定性、每个备选理由、回环记录、成员管理——「后端能调用」不等于「界面上点得到」，前端补齐另开一轮。
- **仍未做（用户已同意不做）**：F07.3 链接读取、N02.x 语音、F28.3 外部 Agent、F35.5 真实微调、F33.3 备份演练、N12.3 区域路由、N06.3 / N06.4 增量重算、F10.1 假设自动写入。

---

*版本：2.0.0 · FromAlpha Studio · 比赛 / 内测版。生成自 coverage.py，接口存在不等于功能完成，Mock/规则结果不等于真实模型。*

---

### 2026-11-08 最后一轮定点修正说明（不改变上表登记状态）

本轮按《最小修正单》修的是**已登记功能的实现缺陷**（硬限制机检、决策切换、自动化归属、
情景重算、长材料检索、画像、导出导入、备份恢复、四语言与质量提示等），**没有新增功能项、
没有开放任何后置/封禁项**，因此上表 182 个小条目的状态标记本轮**维持不变**。
第三批条件性风险逐条明确记录、保持默认封禁；真实模型、替身模型、未启用分别写清，
详见同包 `修正单执行报告_2026-11-08.md`（第六、七节）。本表仍由 `senta/framework/coverage.py`
登记册渲染，为单一事实来源。


## 2026-11-08晚收工口径
登记状态不在本轮重新逐项评定；它不是零缺陷证明，也不是182个独立产品功能。已知范围、原HTTP动作反例缺口、真实双模型未复验与11项后置，统一见根目录 README 的“边界”一节。
