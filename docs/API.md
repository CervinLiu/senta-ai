> 本文档写于 2026 年 11 月的迭代过程，保留当时的文件名、测试数字与状态描述。部分旧锚点（如 `CURRENT-STATUS.md`、`*-final.md`）已不在本仓库中；当前状态以根目录 [README](../README.md) 与 [文档索引](README.md) 为准。

# API · SDA 公共契约 2.0

> **范围状态（2026-10-23，D-025）**：本文档描述已交付端点；用户画像（1.0.3）、视觉 OCR 结构化（1.0.4）、
> 语音转写（1.0.5）、向量检索（1.0.6）、多供应商真实模型（1.0.7）、多维路由（1.0.8）、限流/告警（1.0.9）、
> 生产部署与备份恢复（1.0.10）、微调数据管线（1.0.11）、硬件 Connector 与 Device API（1.0.12）、
> 验收补缺：任务撤销/结构化复盘/连接器调用审计/租户隔离（1.0.13）已交付；
> SDA 1.0 必完成范围已全部落地（验收补缺项随对应子系统交付，见 CHANGELOG）。
>
> **1.0.17 增量（2026-10-28，SDA-ISO/GOV/VOICE/STREAM）**：新增隔离体系（三层隔离 + 八维上下文 + 双重拒绝）、
> 自动分权（L0~L5 分级 + 能力经纪 + 审计九字段）、IP 区域路由（四区域 + 安全默认 + 脱敏审计）、
> 语音输入管线（三态转写 + 确认门 + 双通道协议）、SSE 流式事件（16 类白名单 + Last-Event-ID 续传），
> 共 29 个新端点。
>
> **2.0.0 破坏性变更（2026-10-25 拍板 D-117，SDA-API-002）**：存量 93 端点信封**整体迁移**到六字段统一信封，
> 旧四字段 `{schema_version, trace_id, status, data}` 与单层 `{error:{...}}` 形态**整体移除、无过渡期**
> （无外部消费者；回滚 = revert 到 1.0.17 tag）。按 `data` 键读取的客户端不受影响；信封世代演进走
> `api_version` 字段，URL 前缀 `/v1` 不变。

## 通用约定

前缀 `/v1`；JSON；ISO-8601；所有请求带 `request_id`、`project_id`（适用时）、`idempotency_key`（写操作）；响应带 `trace_id`、`request_id`。错误统一为六字段信封内的 `error` 子对象 `{code, message, retryable, details}`。模型名、供应商和密钥只存在服务端配置。

**响应信封（2.0.0 起全端点单轨，D-117）**：

- 全部端点（存量 93 + 隔离 27 + SSE 2 + 管理面预留）统一六字段信封：
  `ok`（布尔，成功 true / 失败 false）、`data`（业务载荷，失败恒 null）、`error`（错误子对象，成功恒 null）、
  `trace_id`（追踪 ID）、`request_id`（请求 ID）、`api_version`（固定 `v1`）；完整形态
  `{"ok": true, "data": {}, "error": null, "trace_id": "", "request_id": "", "api_version": "v1"}`；
  失败时 `ok=false`、`data=null`，`error` 子对象恒为 `{code, message, retryable, details}`，响应头带 `X-Trace-Id`。
- 旧信封 `{schema_version, trace_id, status, data}` 与单层错误 `{error:{code,message,retryable,details}}` 已移除；
  迁移影响面与回滚策略见 CHANGELOG 2.0.0 节。`/v1/health` 与 `/v1/metrics` 同样迁入六字段（D-122，不留豁免）。

**错误码清单**：`validation_error`(400) / `unauthorized`(401) / `permission_denied`(403) / `not_found`(404) / `conflict`(409) / `rate_limited`(429) / `model_unavailable`(503) / `high_risk_blocked`(403) / `insufficient_scope`(403) / `enrollment_state`(409)。框架层错误（认证依赖、请求校验）与业务错误走同一信封结构，错误来源不同不分叉。

**流式（SSE）**：`GET /v1/isolation/tasks/{task_id}/events` 返回 `text/event-stream`；断线重连带 `Last-Event-ID` 头或 `?since_sequence=` 查询参数，服务端从事件库补发该点之后的事件，不重新执行任何外部副作用（执行与事件分离）；16 类事件白名单：task.created / task.classified / task.started / transcript.partial / transcript.final / model.started / model.partial / model.completed / deliberation.started / deliberation.dissent / approval.required / tool.started / tool.completed / provenance.created / task.completed / task.failed；每个事件必带 `event_id / sequence / task_id / session_id / timestamp / trace_id / payload_schema_version`。

**租户隔离（1.0.13）**：所有项目级端点接受 `X-Tenant-Id` 头（缺省 `default`，与限流 key 同源）；创建/列表按租户过滤；跨租户访问项目资源一律 403（不区分 404/403，不泄露资源是否存在）。后续资源（决策/证据）经 project_id 间接隔离。

## 项目/会话

- `POST /v1/projects` 创建项目
- `GET /v1/projects/{id}` 获取项目摘要
- `PATCH /v1/projects/{id}` 修改项目元数据
- `DELETE /v1/projects/{id}` 删除项目及可删除数据
- `POST /v1/projects/{id}/conversations` 创建会话
- `POST /v1/conversations/{id}/messages` 发送消息，返回聊天回复、澄清项和上下文变更
- `POST /v1/conversations/{id}/compress` 压缩并生成快照
- `GET /v1/projects/{id}/context` 获取按权限裁剪的上下文

## 证据/多模态

- `POST /v1/projects/{id}/evidence` 上传文件、图片、音频或外部引用（图片自动走 OCR + 版面/表格/图表/视觉关系结构化，音频自动走语音转写 + 时间段/词级时间结构化，返回 `analysis` 摘要）
- `POST /v1/evidence/{id}/extract` 运行提取
- `GET /v1/evidence/{id}` 获取结构化证据、区域和来源
- `PATCH /v1/evidence/{id}` 人工修正分类/事实（含 `extracted_text`：转写不可用时可提交人工转写）
- `DELETE /v1/evidence/{id}` 删除证据

**图片证据响应语义（1.0.4）**：上传/提取图片时 `regions` 包含 `page-1`（整页）、`table-N`（含 `table` 二维数组）、
`chart-N`（含 `relations`：label/bar，bar 带 `bbox` 与 `height_rank`）、`flowchart-N` 与 `shape-N-M`（connector 关系带
`from/to/orientation`）、`line-N`（行级文本块，归一化 bbox + 置信度）；`relations` 类型含 `caption_of`（题注）。
`extraction_meta` 记录引擎（tesseract/gateway/none）、语言、词数、表格/图表/形状计数与 `degraded` 降级原因——
OCR 不可用时降级为本地版面分析并在 meta 显式标注，绝不静默返回空。

**音频证据响应语义（1.0.5）**：上传/提取音频时 `regions` 为单个 `transcript` 区域（bbox 全幅，text 为全文）；
时间段结构在 `extraction_meta.segments`：`[{start, end, text, speaker, confidence, words:[{start,end,word}]}]`
（时间单位秒；词级时间戳在 words；speaker 引擎不支持时为 null，`diarization="unsupported"` 如实标注）。
`extracted_text` 按段成行；引擎不可用/音频损坏/数字静音时留空（不写占位文本，避免污染事实候选），
`degraded`/`degrade_reason`/`silence` 显式记录；`analysis` 摘要含 engine/degraded/degrade_reason。
转写由本地 whisper 引擎完成（faster-whisper，tiny 默认），供应商网关仅在本地失败时非 mock 兜底。
## 决策

- `POST /v1/projects/{id}/decisions` 创建决策
- `GET /v1/projects/{id}/decisions` 列出项目决策（1.0.13）
- `GET /v1/decisions/{id}` 获取当前上下文和结果
- `PATCH /v1/decisions/{id}/context` 修改并记录版本
- `POST /v1/decisions/{id}/understand` 提取并请求用户确认
- `POST /v1/decisions/{id}/evaluate` 执行约束、评分和决策链
- `POST /v1/decisions/{id}/simulate` 修改变量并比较情景
- `POST /v1/decisions/{id}/self-decide` 运行指定多次自决策略
- `POST /v1/decisions/{id}/synthesize` 综合分支结果
- `POST /v1/decisions/{id}/approve` 用户确认结果/计划
- `POST /v1/decisions/{id}/review` 写入执行后复盘（1.0.13 起落结构化 retrospect 实体：expected 快照自决策结果自动生成，actual/observations/metrics/lessons/rating 由调用方提供；expected 不接受前端传入，防止事后改写预期）
- `POST /v1/decisions/{id}/retrospect` 结构化复盘（与 review 同实体，body 字段 actual_outcome/actual_result/observations/metrics/lessons/rating/plan_id）
- `GET /v1/decisions/{id}/retrospects` 列出复盘（含 expected 快照）

## 群体决策审议（多模型/多线程/多身份）

- `POST /v1/projects/{id}/perspectives` 创建合成视角档案（显式价值观变量 + 维度权重；禁止人口统计推测）
- `GET /v1/projects/{id}/perspectives` 列出视角档案
- `GET /v1/perspectives/{id}` 获取视角档案
- `PATCH /v1/perspectives/{id}` 修改视角档案（demographic_inference_used 禁止置真）
- `DELETE /v1/perspectives/{id}` 删除视角档案
- `POST /v1/decisions/{id}/deliberations` 创建审议（可指定 perspective_ids 与自定义模型分配）
- `GET /v1/decisions/{id}/deliberations` 列出审议
- `GET /v1/deliberations/{id}` 审议详情（含全部响应与综合结果）
- `POST /v1/deliberations/{id}/run` 运行三轮审议（body: `{"resume": true}` 取消后恢复）
- `POST /v1/deliberations/{id}/cancel` 取消运行（未执行任务记 CANCELED，已执行如实保留）
- `POST /v1/deliberations/{id}/synthesize` 重新程序化综合
- `GET /v1/deliberations/{id}/dissent` 少数意见报告（preserved 恒 true，suppressed_count 恒 0）
- `GET /v1/deliberations/{id}/audit` 审议审计事件（与 kernel.audit 双轨）

审议语义：R1 各视角×各模型并行且相互隔离；R2 互审（见其他视角结构化摘要，可改判须说明）；R3 反方/事实/约束/风险/用户利益五类角色独立审查；综合为程序化统计，硬约束淘汰优先于多数投票（冲突记 ConflictSet）；全部模型失败时规则引擎兜底（状态 degraded）。

## 用户画像（SDA-CONV-003，1.0.3 已交付）

- `POST /v1/projects/{id}/profile/items` 创建画像项（body: user_id 缺省 `U-{project_id}`、kind、statement、source、confidence）
- `GET /v1/projects/{id}/profile/items?user_id=&kind=&include_deleted=` 列出画像项
- `GET /v1/projects/{id}/profile` 画像摘要（分层计数、待确认数、已授权营销数）
- `GET /v1/profile/items/{id}` 获取单项
- `PATCH /v1/profile/items/{id}` 修改（仅 statement/kind/confidence/source/editable；kind 由 ai_inference 升级为显式层即"用户确认推测"，留审计）
- `DELETE /v1/profile/items/{id}` 软删除（可恢复）
- `POST /v1/profile/items/{id}/restore` 恢复
- `POST /v1/profile/items/{id}/marketing-authorization` 营销使用授权/撤销（body: `{"allowed": true|false}`）
- `POST /v1/conversations/{id}/profile/extract` 按文本或最近用户消息抽取画像候选（body: `{"text": "...", "use_model": false}`）

画像语义：五类分层 explicit_preference / stable_tendency / current_state / ai_inference / unknown；营销使用默认关闭，创建与 PATCH 直接置真一律 400，必须走授权端点并留审计；AI 推测与未知项不得授权营销；管线抽取候选置信度 ≤0.7 且带来源（conversation:{message_id}），待用户确认；画像与合成视角（PerspectiveProfile）严格区分。

## 执行/连接器/自动化

- `POST /v1/decisions/{id}/plan` 生成执行计划
- `POST /v1/plans/{id}/tasks` 增加/修改任务
- `POST /v1/tasks/{id}/execute` 请求执行，必须经过权限策略
- `GET /v1/executions/{id}` 获取回执
- `POST /v1/plans/{plan_id}/tasks/{task_id}/revoke` 撤销任务（1.0.13；仅 pending/blocked/awaiting_approval/approved 可撤，running 返回 409 只能走补偿；body: {reason, revoked_by}，撤销留痕审计 task.revoked）
- `GET /v1/connectors` 列出能力，不泄露密钥
- `POST /v1/connectors/{id}/invoke` 调用连接器（1.0.13 起调用后必落审计 connector.invoked：status/attempts/idempotent_replay/scopes）
- `POST /v1/automations` 创建触发器
- `PATCH /v1/automations/{id}` 暂停/恢复/修改
- `GET /v1/automations/{id}/runs` 获取运行记录

## 硬件设备（SDA-CON-003，1.0.12 已交付）

- `GET /v1/devices` 列出设备（含状态/能力/连接拓扑，不泄露密钥）
- `GET /v1/devices/{id}` 设备详情
- `POST /v1/devices/{id}/connect` 建立连接（审计 device.connected）
- `POST /v1/devices/{id}/disconnect` 断开连接（审计 device.disconnected）
- `POST /v1/devices/{id}/read` 读取指标（body: {metric}；返回 DeviceReading，quality=ok/degraded/synthetic）
- `POST /v1/devices/{id}/command` 下发指令（body: {action, params, scopes, approved, idempotency_key}）
- `GET /v1/devices/{id}/readings` 读数历史
- `GET /v1/devices/{id}/commands` 指令历史与回执

**硬件语义**：指令与普通连接器完全同链——权限范围 → 外部执行开关（competition Profile 下内置模拟设备豁免，真实设备按预期阻断）→ 风险确认门（中高风险需 approved=true）→ 超时/重试/幂等 → 回执 → 补偿；设备未连接读数/指令返回 503（device_unavailable）；mock 传输读数恒 synthetic（演示数据不冒充真实采集）；比赛串口/传感器具体映射归 CMP-004。真实传输（串口/HTTP/GPIO）按 HardwareConnector 协议接入，密钥走凭据层。

## 微调（SDA-MOD-004，1.0.11 已交付）

- `POST /v1/finetune/datasets` 创建数据集（task ∈ dialogue/preference/classification，train_ratio ∈ [0.5,1.0)）
- `GET /v1/finetune/datasets` 列出数据集
- `GET /v1/finetune/datasets/{id}` 获取数据集（含 stats：条数/token/分布/version）
- `POST /v1/finetune/datasets/{id}/samples` 批量添加样本（任一非法整体拒绝，带序号定位）
- `POST /v1/finetune/datasets/{id}/import` 导入 JSONL（坏行整体拒绝，带行号）
- `GET /v1/finetune/datasets/{id}/export?split=train|valid|all` 导出 JSONL
- `POST /v1/finetune/jobs` 提交微调任务（样本 < 8 拒绝；响应带锁定的 dataset_version）
- `GET /v1/finetune/jobs` 列出任务
- `GET /v1/finetune/jobs/{id}` 查询任务（非终态自动向 provider 同步状态）
- `POST /v1/finetune/jobs/{id}/cancel` 取消任务（终态返回 409）

**微调语义**：数据集 version = 样本内容哈希（同版本同数据）；任务提交即锁定 dataset_version（实验可复现）；
产物只注册不自动生效（接入生产模型路由需显式改配置）；Mock 供应商 metrics 恒带 `synthetic=true`（非真实训练指标）；
脏数据整体拒绝——静默跳过坏行等于给训练投毒。1.0 只内置 mock 供应商，真实供应商按 `FineTuneProvider` 协议接入。

## 认证与令牌（SDA-SEC-001，1.0.16 已交付）

- `POST /v1/auth/token` API Key 换短期令牌对（access + refresh；明文令牌只此一刻返回）
- `POST /v1/auth/token/refresh` 刷新令牌（refresh 轮换，旧票立即作废；重放检测→整个令牌家庭作废；本端点以 refresh_token 即凭据，不另要求 API Key）
- `POST /v1/auth/keys` 创建 API Key（管理面，body: identity_type ∈ user/service/device/admin/internal_worker、identity_id、scopes）
- `GET /v1/auth/keys` 列出本租户密钥（管理面）
- `POST /v1/auth/keys/{key_id}/rotate` 轮换密钥（同身份同租户同 scopes，新旧不并存，旧键立即失效）
- `POST /v1/auth/keys/{key_id}/revoke` 撤销密钥（body: reason）

**认证语义**：五类身份（user / service / device / admin / internal_worker）；API Key 只存哈希，明文仅创建/轮换时返回一次；
失败认证经限流器计数，连续失败达阈值锁定；管理面（key:admin / enrollment:admin / device:admin）与普通面（sda:read / sda:write）分离；
普通面端点错误详情不泄露密钥/令牌/签名（出口脱敏）；生产环境拒绝默认开发密钥启动（强校验，缺失或默认值即拒绝）。

## 设备入网与注册（SDA-SEC-002，1.0.16 已交付）

- `POST /v1/enrollment/requests` 设备发起入网申请（body: device_name、public_key、device_kind、capabilities、note；返回一次性 pairing_code 与过期时间）
- `GET /v1/enrollment/requests/{request_id}` 查询申请（按租户隔离，跨租户 403）
- `GET /v1/enrollment/requests?status=` 列出本租户申请（管理面，enrollment:admin scope）
- `POST /v1/enrollment/requests/{request_id}/approve` 批准（body: pairing_code；管理面）
- `POST /v1/enrollment/requests/{request_id}/reject` 拒绝（body: reason；管理面）
- `POST /v1/devices/{device_id}/heartbeat` 设备心跳（三因子认证：Ed25519 签名 + 时间戳窗口 ±300s + nonce 去重；不经 API Key）
- `GET /v1/devices/{device_id}/status` 设备状态（凭据面，跨租户 403）
- `POST /v1/devices/{device_id}/rotate-key` 轮换设备公钥（管理面，device:admin scope）
- `POST /v1/devices/{device_id}/revoke` 撤销设备（管理面）
- `POST /v1/devices/{device_id}/restore` 恢复设备（管理面）

**入网语义**：配对码一次性、过期、连续错误锁定（失败锁定）；明文只此一刻返回，服务端只存哈希；
设备公钥登记后心跳按 `f"{device_id}|{timestamp}|{nonce}"` 验签，三因子任一不符即拒；nonce 重放与时间戳超窗分别拒绝；
撤销后心跳与状态查询均拒绝，恢复需管理面显式操作。

## 逻辑纠偏验证（SDA-VAL-001，1.0.16 已交付）

- `POST /v1/validation/validate` 校验载荷（body: payload、options、contradiction_rules、ranges、required、spec；返回 issues/suggestions/corrected/requires_confirmation）
- `POST /v1/validation/confirm` 人工确认（body: issues 摘要、approved、corrections）

**纠偏语义**：十类检查（format / type / existence / option / range / duplicate / contradiction / hard_constraint / evidence / risk）；
只报告不改数据（`corrected` 恒为 false）；错误码稳定（validation.missing_field / type_mismatch / reference_missing / invalid_option /
out_of_range / duplicate_item / contradictory_conditions / hard_constraint_violated / evidence_missing / risk_too_high）；
无效选项同时给出 `available_options`；每次校验写审计 validation.checked。

## 抗提示注入（SDA-INJ-001，1.0.16 已交付）

- `POST /v1/projects/{id}/evidence` 响应新增 `injection` 段（blocked / findings / trust / can_instruct）

**信任分级**：七层——system_policy > trusted_config > confirmed_user_fact > unverified_user_input > external_document > model_generated > tool_result；
仅 system_policy 与 trusted_config 可作指令来源；外部文档不得覆盖系统策略；外部内容不能自升信任等级。
摄取外部文档时对抽取文本做注入筛查并落审计 injection.detected（内容保留不删，只是不允许其成为指令）。

## 来源证明（SDA-PRV-001，1.0.16 已交付）

- 输出侧生成 `ProvenanceBundle`：文本统计水印 + 签名信封 + 内容凭证状态
- 验证侧可校验：内容哈希、SDA 版本、决策 ID、模型链类别、证据哈希、时间、locale、key_id

**证明语义**：四类标签 SentaGenerated / SentaAssisted / SentaEdited / SentaDecisionRecord；
签名信封用 Ed25519 对规范化 JSON 签名，验证失败分四类如实区分（内容篡改 / 未知公钥 / 密钥已撤销 / 签名非法）；
统计水印为头部零宽比特段 + 锚点冗余，置信度分母固定为期望长度，低于阈值（0.9）标 low_confidence 但不阻断；
内容哈希覆盖含零宽字符原文（隐藏字符伪造被拦）；C2PA 为协议预留，默认实现如实标注 unsupported。

## 隔离体系 / 自动分权 / 区域路由 / 语音 / 流式（SDA-ISO/GOV/VOICE/STREAM，1.0.17 已交付）

> 三层隔离：用户/租户 → 任务/会话 → 工具/文件/模型/执行权限。所有请求带八维上下文
> （tenant_id / user_id / identity_id / project_id / task_id / session_id / workspace_id / capability_scope），
> 跨用户跨租户在**服务层 + 存储层双重拒绝**。

### 任务运行时（TaskRuntimeService）

- `POST /v1/isolation/tasks` 创建任务（body: session_id、intent、project_id；返回 task_id / execution_id / workspace_id / context_snapshot_id 四 ID）
- `GET /v1/isolation/tasks` 列出本人任务（按 user_id 强制过滤）
- `GET /v1/isolation/tasks/{task_id}` 读取任务（跨用户 403，不泄露存在性）
- `POST /v1/isolation/tasks/{task_id}/cancel` 取消（body: reason）
- `POST /v1/isolation/tasks/{task_id}/finish` 完成（body: result、error）
- `POST /v1/isolation/tasks/{task_id}/transition` 状态迁移（body: status；非法迁移 409）

**状态机**：pending → running → succeeded / failed / canceled；终态不可再迁移。

### 工作区沙箱（WorkspaceSandbox）

- `POST /v1/isolation/tasks/{task_id}/workspace/files` 写文件（body: path、content；配额默认 10MB/文件、1MB 输出）
- `GET /v1/isolation/tasks/{task_id}/workspace/files?path=` 读文件
- `DELETE /v1/isolation/tasks/{task_id}/workspace/files?path=` 删文件
- `GET /v1/isolation/tasks/{task_id}/workspace` 工作区信息（相对路径、配额）

**沙箱语义**：根目录 `workspace/{tenant}/{user}/{task}/`；拒绝绝对路径、`..`、`~`、null 字节、符号链接逃逸（403 `security.sandbox_escape`）；并发工具数与执行时长受配额约束；网络/连接器/模型区域按策略门控。

### 受控只读投影（ProjectionService）

- `POST /v1/isolation/tasks/{task_id}/snapshots/user-graph` 用户图谱快照（深拷贝 + AI_INFERENCE 标注，任务侧只读）
- `POST /v1/isolation/tasks/{task_id}/snapshots/core-context` 核心上下文快照（深拷贝，任务不得覆盖原件）
- `GET /v1/isolation/tasks/{task_id}/snapshots` 列出任务快照
- `GET /v1/isolation/snapshots/{snapshot_id}` 读取快照（再深拷贝返回）
- `POST /v1/isolation/tasks/{task_id}/profile-proposals` 发起画像更新提案（body: target_item_id、kind、statement、reason）
- `GET /v1/isolation/profile-proposals` 列出提案
- `POST /v1/isolation/profile-proposals/{proposal_id}/decide` 决断（body: approved）
- `POST /v1/isolation/profile-proposals/{proposal_id}/apply` 应用（pending → approved → applied 唯一链）

### 自动分权（TaskClassifier + PolicyEngine + CapabilityBroker）

- `POST /v1/isolation/tasks/{task_id}/classify` 任务分级（body: intent、signals；返回 L0~L5 + 判定原因 + 执行档案）
- `GET /v1/isolation/tasks/{task_id}/classification` 读取分级
- `POST /v1/isolation/capabilities/requests` 申请门控能力（external:write / device:control / net:outbound；任务侧申请不授予）
- `POST /v1/isolation/capabilities/grants/{grant_id}/grant` 授权（授权侧显式）
- `POST /v1/isolation/capabilities/grants/{grant_id}/revoke` 撤销
- `GET /v1/isolation/capabilities/grants` 列出授权

**分级语义**：L0 离线本地 / L1 琐碎 / L2 标准 / L3 决策 / L4 审议 / L5 高风险；八项信号（intent、risk_level、外部工具、持久化改写、跨用户租户、敏感数据、海外模型、证据充分度）综合判定；**只升不降**，用户声明等级不能把高风险任务降级；外部副作用或高风险动作类别强制 L5 且需审批；**意图关键词兜底**（F-83）：调用方漏传风险信号时，"删除数据库""给供应商付款"类高风险自然语言意图仍强制 L5（显式 action_category 优先，安全意图不误伤）；分级审计九字段（classification / classification_reasons / selected_profile / allowed_capabilities / denied_capabilities / model_pool / requires_approval / policy_version + 八维上下文）。

### IP 区域路由（RegionResolver + NetworkPolicy + RegionalModelRouter）

- `GET /v1/isolation/region/policy` 读取网络策略（allowed / deny / prefer_model_regions / cross_region_fallback / sensitive_data_cross_region_policy）
- `POST /v1/isolation/region/resolve` 解析区域（body: user_choice、tenant_region、ip、compliance_allows_user_choice）
- `POST /v1/isolation/region/route` 模型路由（body: candidates、user_region；返回排序后适配器与审计）

**区域语义**：四区域（mainland_cn / hong_kong_macau_tw / oversea / unknown）；用户显式选择（合规允许时）> 租户配置 > IP 参考（仅配 geo_lookup 时，只存稳定哈希）> **unknown 不猜，走安全默认序**；deny 区适配器剔除；允许的跨区 Fallback 落审计；**审计不存原始 IP 与密钥**（载荷自检拒敏感字段名）。

**GeoIP（2.0.0 SDA-GOV-009）**：IP 参考位可选注入 MaxMind GeoLite2-Country 库（`isolation.geoip.db_path`，`maxminddb` 纯读取器，lazy import）。`lookup()` 永不抛错：库缺失/损坏/IP 不在库/解析异常 → `unknown`；ISO 映射 `CN→mainland_cn`、`HK/MO/TW→hong_kong_macau_tw`、其他有效 ISO→`oversea`。库文件经 `scripts/update_geoip.py` 月更（下载 → 校验可打开 → 原子替换；失败保留 last-known-good 旧库 + `ops.geoip_update_failed` 审计 + 告警计数）。**IP 只是路由参考，不是身份证明**——身份由用户/设备令牌与签名提供。本产品含 MaxMind GeoLite2 数据（署名见 README 与 OpenAPI description）。

### 语音输入管线（VoicePipeline，SDA-VOICE-001/002）

> 独立管线：AudioCapture → VAD → Denoise → StreamingASR → Punctuation → LanguageDetection
> → ContextCorrection → IntentParser → TaskClassifier → SDA。三态转写分离：
> transcript_raw（一字不改）/ transcript_normalized（规则纠正 + 原因列表）/ transcript_confirmed（用户确认版）；
> `decision_text()` 确认前取 normalized、确认后取 confirmed，两者分别可审计。低置信度（<0.6）叠加高风险必须人工确认。

**诚实口径**：本地 faster-whisper 通道默认注册（引擎不可用时显式降级并记录原因）。云端通道按区域选供应商（2.0.0 SDA-VOICE-002，需 `isolation.voice.cloud_enabled` 且对应密钥非空，缺失即不注册）：豆包（火山 openspeech REST，自实现 HMAC-SHA256 V4 风格签名）覆盖 `mainland_cn` / `hong_kong_macau_tw`，Gemini（generateContent + SpeechAnalysisResult schema 校验）覆盖 `oversea`；网关中立骨架 `cloud-gateway` 不限区域兜底。**本轮为协议级适配 + `httpx.MockTransport` 全覆盖，无真实供应商联调数据**——任何失败显式降级（`segments=[{"degrade_reason": ...}]`），绝不抛错、绝不静默空串。

### 流式事件（SDA-STREAM-001）

- `GET /v1/isolation/tasks/{task_id}/events` SSE 流（Last-Event-ID 续传，只补发不重执行）
- `POST /v1/isolation/tasks/{task_id}/events` 事件上报（body: type、payload、session_id；type 须在 16 类白名单内）

## 导入导出与开发者扩展

- `GET /v1/decisions/{id}/export?format=json|markdown|brief`
- `POST /v1/decisions/import`
- `GET /v1/schemas/{name}` 获取版本化 Schema
- `POST /v1/webhooks/{source}` 接收外部事件
- `GET /v1/health`、`GET /v1/metrics`（权限控制）

## 最小核心对象

`Project`、`Conversation`、`Message`、`EvidenceObject`、`DecisionContext`、`DecisionBranch`、`DecisionResult`、`Scenario`、`ExecutionPlan`、`Task`、`ExecutionReceipt`、`Retrospect`（1.0.13：执行后复盘实体，expected 快照自 DecisionResult）、`UserProfile`、`UserProfileItem`、`Automation`、`AuditEvent`、`ModelCall`。硬件（1.0.12）：`Device`、`DeviceReading`、`DeviceCommand`。群体决策：`PerspectiveProfile`、`ModelAssignment`、`Deliberation`、`DeliberationRound`、`PerspectiveResponse`、`ConflictSet`、`DissentReport`、`ConsensusResult`、`DeliberationAuditEvent`。隔离体系（1.0.17）：`TaskExecution`（task_id / execution_id / session_id / project_id / tenant_id / user_id / identity_id / workspace_id / context_snapshot_id / user_graph_snapshot_id / core_context_snapshot_id / classification / status / result / error）、`TaskWorkspace`、`ContextSnapshot`（SnapshotKind: user_graph / core_context）、`ProposedProfileUpdate`（pending → approved → rejected / applied / withdrawn）、`TaskClassification`、`CapabilityGrant`、`StreamEvent`。完整字段见 `DATABASE-final.md` 与 `CONTEXT-ARCH-final.md`。
