# CHANGELOG

## 2026-10-28 · 2.0.0 信封单轨化 + 管理面休眠预留 + 语音双供应商 + GeoIP（SDA-API-002 / SDA-SEC-003 / SDA-VOICE-002 / SDA-GOV-009，**破坏性变更**）

> **破坏性变更（Breaking）**：存量 93 端点响应信封从旧四字段 `{schema_version, trace_id, status, data}`
> 整体迁移到六字段 `{ok, data, error, trace_id, request_id, api_version}`；旧信封与单层错误
> `{error:{...}}` 形态整体移除，**无过渡期**。按 `data` 键读取的客户端不受影响；按
> `schema_version` / `status` 解析的客户端必须迁移。当前无外部消费者（迁移成本最低点，
> D-117 用户拍板）；回滚 = revert 到 1.0.17 tag + 重跑测试 + serve 烟测（分钟级）。
> URL 前缀 `/v1` 不变；信封世代演进走 `api_version` 字段。镜像 tag：`sda:2.0.0-lite` / `sda:2.0.0-full`。

### 一、信封整体迁移（SDA-API-002）

- **单点改造** `senta/api/deps.py`：`ok()` 签名从 `trace_id` 改为 `request`（trace_id 与 request_id 在 request.state 同源注入），新增 `request_id_of()` 与模块级 `API_VERSION = "v1"` 常量；信封唯一定义点。
- **错误出口统一** `senta/api/app.py`：删除 `_is_new_style_route()` / `_wrap_error()` 路由家族分流，提取模块级 `_error_envelope()` 恒返回六字段失败信封；三个异常处理器（SDAError / HTTPException / RequestValidationError）改调。
- **漏气点收口**（行为修复）：限流中间件 429 此前绕过信封直接返回 `exc.to_envelope()`，isolation 路由与其他路由 429 形状不一致——现一并走六字段；`projects.py` 消息端点内联 `try/except SDAError → JSONResponse(400)` 删除，改直接抛出由框架收口（修复全部 SDAError 被一律压成 400、丢失 not_found→404 等状态区分的问题）。
- **存量路由机械替换**：15 个路由文件 100+ 处 `ok(x, trace_id_of(request))` → `ok(x, request)`；`/v1/health` 裸载荷与 `/v1/metrics` 一并迁入六字段（D-122，否决豁免提案——豁免会引入第三种响应形态；Docker HEALTHCHECK 只断言 HTTP 200 不受影响）。
- **双轨制历史遗产清理**：`isolation.py` / `stream.py` 删除 25+ 处 `try/except SDAError → fail()` 样板与局部 `fail()/_handle()/_STATUS_MAP`，错误出口全部收口到框架处理器；局部 `ok()` 保留（201 状态码需要 JSONResponse）；解除 stream→isolation 的 `fail` import 耦合。**EventStore 重放逻辑（store.since / generate）零触碰**（F-77 结构性保证不变）。
- **文档与契约同步**：`docs/API-final.md` 信封双轨节改写为单轨；OpenAPI description 重写；`tests/test_api_contract.py` 双轨断言改写为"存量路径同样六字段"；health 相关三处测试断言改读 `data` 子对象。

### 二、管理面休眠预留（SDA-SEC-003）

- 12 个 admin 端点始终注册 + `admin_gate` 依赖恒返 403（`admin_dormant`）——休眠态而非 404，
  管理前端就绪后经部署侧开关 `SDA_ADMIN_ENABLED` 放权，代码零改动；休眠不依赖 scope 缺失
  （dev/test 匿名持 ALL_SCOPES，缺 scope 不等于休眠）。

### 三、语音双供应商适配层（SDA-VOICE-002，已交付）

- 新增 `senta/voice/cloud.py`：`DoubaoVoiceProvider`（火山引擎 openspeech 录音文件识别 REST：提交 `/api/v1/auc` → 轮询 `/auc/query` → utterances 解析；自实现 HMAC-SHA256 V4 风格请求签名，密钥走 `X-Api-*` 头）与 `GeminiVoiceProvider`（`generateContent` 音频输入；密钥走 `x-goog-api-key` 头**不进 URL 查询串**防外泄；结构化输出经 `SpeechAnalysisResult` schema 校验，不符显式降级）。httpx 直调，零新增 SDK。
- 区域→供应商选择放 VoiceRouter 层（最小侵入、向后兼容）：`ChannelConfig.regions` + `route(region=...)`；`mainland_cn` / `hong_kong_macau_tw` → `cloud-doubao`，`oversea` → `cloud-gemini`，`unknown` 不选云端（本地降级 + 区域原因入 reason）；网关中立骨架 `cloud-gateway` 不限区域兜底，三个云端实现并存。
- 装配期**密钥缺失不注册**对应通道 + info 日志说明（`SDA_ISOLATION_VOICE_DOUBAO_APP_ID/TOKEN/CLUSTER`、`SDA_ISOLATION_VOICE_GEMINI_API_KEY/MODEL` 环境变量注入，禁止进日志审计）；降级语义对齐存量：任何失败 → `segments=[{"degrade_reason": ...}]`，绝不抛错、绝不静默空串。
- **诚实口径**：本轮为协议级适配 + `httpx.MockTransport` 全覆盖（22 个新测试：成功结构化 / schema 不符 / 超时 / 401 / 安全拦截 / 轮询超时 / 签名确定性），**无真实供应商联调数据**；联调接入点 = 密钥注入后自动生效，无代码开关。

### 四、GeoIP 商用接入（SDA-GOV-009，已交付）

- 仅新增 1 个运行时依赖 `maxminddb>=2.6`（MaxMind 官方纯读取器，零传递依赖，lazy import——未配置 geoip 时服务零感知）；新增 `senta/isolation/geoip.py`：`MaxMindGeoLookup`（lazy open；`lookup()` **永不抛错**——库缺失/损坏/IP 不在库/解析异常 → `"unknown"`；`available` / `last_error` / `metadata()`）、`iso_to_region()`（`CN→mainland_cn`；`HK/MO/TW→hong_kong_macau_tw`；其他有效 ISO→`oversea`；空/异常→`unknown`）、`update_database()`（下载 → 归档提取 .mmdb → 临时副本校验可打开 → 同目录 `os.replace` 原子替换；失败保留旧库）。
- RegionResolver 接入（向后兼容小增强）：geo 返回 `"unknown"` 时 `basis` 落 `policy_default` 并追加 reason，与无库行为完全一致；app.py 条件装配——库可用才注入 `geo_lookup`；health / metrics 暴露 geoip 状态（available / build_epoch，无 IP 无密钥）。
- 月更 `scripts/update_geoip.py`：失败处理 = 保留 last-known-good 旧库（绝不删除清空）+ `ops.geoip_update_failed` 审计 + error 日志 + AlertManager 计数；退出码 0/1 供 cron 判定。三处 MaxMind 署名（README / `docs/API-final.md` / OpenAPI description）。
- 硬约束逐条保持：IP 绝不作身份证明；unknown 不猜；审计只存 `stable_hash({"ip": ip})[:16]`；`RegionAuditLog._assert_no_secrets` 载荷自检不动。**不造二进制 .mmdb 测试 fixture**——真实库验证留联调期手工烟测（39 个新测试：映射全分支 / 缺失 / 损坏 / 异常 IP / resolver 新分支 / 月更五类失败路径 + 旧库保留 + 路径穿越防御）。

### 五、信封契约巡天与实测口径（团长实测，D-121）

- 新增 `tests/test_envelope_contract.py`：遍历路由注册表**自动发现**（不手写端点清单，防迁移漏端点）+ 无参数路由实弹探测 + 占位 ID 探测，断言每个响应恒为六字段信封；管理面 12 端点休眠/认证两态覆盖。
- 741 测试（37 文件）全过；评估案例集 54/54；实测 **153 路由对象 / 127 唯一路径**（112 存量 + 29 新增 + 12 admin；OpenAPI 同口径 153 操作，PUT 为首个 put 路由）；仅 1 个新增运行时依赖（maxminddb）；`docs/openapi.json` 已重导（2.0.0）。

## 2026-10-28 · 1.0.17 隔离与自治基线：沙箱隔离 + 自动分权 + IP 区域路由 + 原生语音管线 + 流式契约（SDA-ISO-001/002/003 · SDA-GOV-008 · SDA-VOICE-001 · SDA-STREAM-001 · SDA-API-001，**Isolation & Autonomy Baseline**）

本轮一次性交付五大子系统 + 92 项新增测试，全量 **635 测试全过**，需求文档第六节 20 项点名测试全部落地。标记 **SDA 1.0.17 Isolation & Autonomy Baseline**。

### 一、沙箱隔离体系（SDA-ISO-001/002/003）

- **三层隔离**：用户/租户 → 任务/会话 → 工具/文件/模型/执行权限；八维上下文（tenant_id / user_id / identity_id / project_id / task_id / session_id / workspace_id / capability_scope）随请求全链传递，`RequestContext` 冻结不可变。
- **双重拒绝**：跨用户跨租户访问在服务层（`ensure_user_access`：user_id 强制相等、租户按实体携带情况校验）与存储层（`UserScopedRepository`：save 强制归属改写、list 注入 user_id 过滤）各拒一次，错误码稳定不泄露存在性。
- **任务四 ID**：task_id / execution_id / workspace_id / context_snapshot_id；状态机 pending → running → succeeded / failed / canceled，非法迁移 409。
- **受控只读投影**：`ProjectionService` 对用户图谱与核心上下文做深拷贝快照（AI_INFERENCE 项标注 `is_inference`），任务侧只读；画像更新必须走提案链（pending → approved → applied 唯一链），任务不得直接改写原件。
- **工作区沙箱**：根目录 `workspace/{tenant}/{user}/{task}/`；拒绝绝对路径 / `..` / `~` / null 字节 / 符号链接逃逸（403 `security.sandbox_escape`）；文件 10MB、输出 1MB、执行 300s、并发工具 4 的默认配额；网络 / 连接器 / 模型区域按策略门控。

### 二、自动分权（SDA-GOV-008）

- **L0~L5 六级**：离线本地 / 琐碎 / 标准 / 决策 / 审议 / 高风险；TaskClassifier 八项信号（intent、risk_level、外部工具、持久化改写、跨用户租户、敏感数据、海外模型、证据充分度）综合判定。
- **只升不降**：空意图显式落 L0；`declared_level` 只能升不能降；外部副作用或高风险动作类别强制 L5 且需审批；用户不可伪造 risk_level（capability_scope 服务端签发）；**意图文本关键词兜底**（F-83）：调用方漏传 action_category / risk_level 时，"删除数据库""给供应商付款"类意图仍强制 L5，安全意图不误伤。
- **能力经纪**：`external:write` / `device:control` / `net:outbound` 三项门控能力不随等级预置，任务侧申请不授予、授权侧显式 grant、可 revoke、全程审计。
- **分级审计九字段**：classification / classification_reasons / selected_profile / allowed_capabilities / denied_capabilities / model_pool / requires_approval / policy_version + 八维上下文。

### 三、IP 区域路由（SDA-GOV-008）

- **四区域**：mainland_cn / hong_kong_macau_tw / oversea / unknown；用户显式选择（合规允许时）> 租户配置 > IP 参考（仅配 geo_lookup 时，只存稳定哈希）> **unknown 不猜，走安全默认序**（国内优先）。
- **路由五项策略**：allowed / deny / prefer_model_regions / cross_region_fallback / sensitive_data_cross_region_policy；deny 区适配器剔除、prefer 组内优先、允许的跨区 Fallback 垫底并落审计、敏感数据默认阻断跨区。
- **审计脱敏**：区域审计只存 `stable_hash` 前 16 位，载荷自检拒敏感字段名——**不记录完整 IP 和密钥**。

### 四、原生语音管线（SDA-VOICE-001）

- **独立阶段链**：AudioCapture → VAD → Denoise → StreamingASR → Punctuation → LanguageDetection → ContextCorrection → IntentParser → TaskClassifier → SDA；不把语音简化为一次性 speech_to_text。
- **三态转写分离**：transcript_raw（一字不改）/ transcript_normalized（规则纠正 + 原因列表）/ transcript_confirmed（用户确认版）；`decision_text()` 确认前取 normalized、确认后取 confirmed，谁也不是谁的伪装。
- **确认门**：confidence < 0.6 且 risk=high → 必须人工确认后才可进入决策或外部执行。
- **协议不写死供应商**：SpeechProvider / StreamingSpeechProvider / VoiceRouter 三协议，本地 faster-whisper 通道默认注册（引擎不可用显式降级），云端通道（豆包 / 腾讯云 / 阿里云 / Gemini）协议预留需显式开启——**本轮无真实供应商联调数据**。
- 能量 VAD（相对阈值捕捉小声语音）、脚本级语言检测（zh / ja / en / zh-en / unknown）、本地优先质量信号升云端的通道路由。

### 五、前端 / API 准备（SDA-API-001）

- **新信封六字段**：`ok / data / error / trace_id / request_id / api_version`；29 个新端点（隔离 27 + SSE 2）统一新信封，存量 93 端点零改动（全量迁移待产品拍板）。
- **16 类 SSE 事件白名单**（与需求文档第五节逐条对齐）：task.created / task.classified / task.started / transcript.partial / transcript.final / model.started / model.partial / model.completed / deliberation.started / deliberation.dissent / approval.required / tool.started / tool.completed / provenance.created / task.completed / task.failed；每事件必带 event_id / sequence / task_id / session_id / timestamp / trace_id / payload_schema_version。
- **断线重连不重复执行**：Last-Event-ID 头或 `?since_sequence=` 续传；EventStore 只记录重放、无任何执行钩子（结构性保证）；未知 ID 从头补发由客户端去重。
- **错误结构稳定**：框架层错误（HTTPException / 请求校验）与业务错误（SDAError）走同一信封结构，按路由家族分流（新端点六字段 / 存量 error 单层），前端错误解析器只写一份；错误码清单进 OpenAPI 描述。

### 六、测试与验证

- 新增 92 项测试：隔离体系 27 + 分级分权 14 + 区域路由 11 + 语音管线 16 + 流式事件 11 + API 契约 13。
- 需求文档第六节 20 项点名测试全覆盖（跨用户/跨租户拒绝、图谱/核心上下文不可改、工作区互不可见、未授权工具拒绝、L0/L1 最短路径、L5 强制审批、不静默降级、IP unknown 安全默认、跨区拒绝、Fallback 审计、不记录 IP 密钥、流式 partial/final 顺序、语音三态分离、低置信度确认门、中英混合与日语路由、API 错误结构稳定、SSE 重连不重执行、DTO 与 OpenAPI 一致）。
- 全量回归：**635 项通过、0 失败、0 跳过**（543 基线 + 92 新增）。
- **交付收尾（F-84）**：sda-runtime 自包含性验证发现 `senta/isolation/__init__.py` 未导出 classify/policy/region 三模块的 22 个公开符号（`from senta.isolation import TaskClassifier` 报 ImportError）→ 补齐 import 与 `__all__`，与 voice/streaming 子包导出风格对齐；导入验证 + 635 测试回归 + 双包重建全部复验通过（包内文件逐一比对为最新版）。

---

## 2026-10-24 · 1.0.16 商业就绪加固：安全基线 + 统一身份 + 纠偏验证 + 抗注入 + 来源证明（SDA-SEC-001 / SDA-SEC-002 / SDA-I18N-001 / SDA-IDN-001 / SDA-VAL-001 / SDA-INJ-001 / SDA-PRV-001，**Commercial-Ready Framework Baseline**）

本轮一次性交付七个子系统 + 全量验证，标记 **SDA 1.0.16 Commercial-Ready Framework Baseline**。

### 一、安全基线（审计修复）

- **认证三级降级**：出示凭据 → 验证（失败计入 `FailedAuthLimiter`）→ 无凭据且无材料 → 开发态匿名全 scope / 生产态仅 read-write；无凭据但携带材料 → 401。生产环境强校验拒绝默认开发密钥（缺失或默认值即拒绝启动）。
- **管理面与普通面分离**：`key:admin` / `enrollment:admin` / `device:admin` 三类管理 scope 与 `sda:read` / `sda:write` 普通 scope 分离；普通主体访问管理面一律 403 insufficient_scope。
- **出口脱敏**：`senta/auth/redaction.py` 覆盖密钥/令牌/签名/私钥头（含残缺私钥头兜底模式）；公钥 PEM 块采用"先占位保护、跑完还原"机制，避免误伤公钥同时不漏私钥。
- **令牌家庭轮换**：HMAC-SHA256 紧凑令牌；refresh 轮换，旧票立即作废；refresh 重用 → 整个 family 作废。
- **路由层级修正**：设备端点挂载在顶层 `/v1/devices/...`（嵌在 `/enrollment` 下会偏离 API 契约）；refresh 端点免 API Key（refresh_token 即凭据）。
- **存储抽象真实签名修正**：`DocumentRepository.save(kind, business_id, project_id, doc)` / `get_by_business_id(kind, business_id)` / `list(kind, project_id=None, filters=None, limit, offset)`；租户隔离经 `project_id` 实现（与 finetune 惯例一致）；落库文档必须含 `internal_id`。
- **`use_enum_values=True` 兼容层**：`SdaEntity` 经校验后枚举字段已是 str，`.value` 会抛 AttributeError —— 新增 `_status_str()` 兼容层。

### 二、B1 设备入网与注册（SDA-SEC-002）

一次性配对码（过期 + 单次使用 + 连续失败锁定）、批准/拒绝、设备 ID 与能力登记、公钥登记、心跳、状态查询、重新绑定（rotate-key）、撤销、恢复、nonce 防重放、时间戳窗口。
API：`POST /v1/enrollment/requests`、`GET /{id}`、`POST /{id}/approve`、`POST /{id}/reject`、`POST /v1/devices/{id}/heartbeat`、`GET /v1/devices/{id}/status`、`POST /v1/devices/{id}/rotate-key`、`POST /v1/devices/{id}/revoke`、`POST /v1/devices/{id}/restore`。
设备三因子认证：`f"{device_id}|{timestamp}|{nonce}"` Ed25519 签名 + ±300s 窗口 + 每设备 nonce 去重。

### 三、B2 密钥证明与后台保护（SDA-SEC-001）

五类身份（user / service / device / admin / internal_worker）；API Key 哈希存储 + 创建/轮换/撤销；短期 Access Token + Refresh 轮换；scopes 权限范围；设备公钥签名验证；时间戳 + nonce；失败认证限速；管理/普通接口分离；日志脱敏；生产环境拒默认开发密钥；**全程不保存真实密钥**（明文只在创建/轮换响应返回一次）。

### 四、B3 四语言国际化（SDA-I18N-001）

支持 zh-CN / zh-TW / en / ja-JP，覆盖错误、风险等级、决策状态、审批状态、安全拒绝、纠偏、身份回复、审计标题、设备状态、来源状态。
稳定 `error_code` + locale message；解析优先级 `X-Locale` 显式 > `Accept-Language`（q 值排序）> 部署默认；显式不支持语言回落默认，不串用协商头。
实现：`SDAError` 增加 `message_key` / `message_params`，`to_envelope(locale)` 查目录渲染，code 永不翻译。

### 五、B4 Senta 统一身份（SDA-IDN-001）

`SentaIdentityPolicy` / `IdentityDetector` / `OutputNormalizer` 三件套：统一以 Senta 身份作答、不冒充底层供应商；可如实披露多模型协同。
检测覆盖中英日 11 条句式；"领属语境"豁免（`ChatGPT 的替代方案` 属提及他人而非自称）；规范化留痕（violations + corrections）并写入审议统计。

### 六、B5 逻辑纠偏验证层（SDA-VAL-001）

十类检查：格式 / 类型 / 存在性 / 选项 / 范围 / 重复 / 矛盾 / 硬约束 / 证据 / 风险。
铁律：**只报告不改数据**（`corrected` 恒 False）、错误码稳定、列出可用选项（`available_options`）、需人工确认、每次校验写审计。

### 七、B6 抗提示注入（SDA-INJ-001）

七层信任分级：system_policy > trusted_config > confirmed_user_fact > unverified_user_input > external_document > model_generated > tool_result。
仅 system_policy 与 trusted_config 可作指令来源；**外部文档不得覆盖系统策略**；外部内容不能自升信任等级。
摄取外部文档时做注入筛查（四类：instruction_override / role_switch / exfiltration / policy_impersonation × 中英日 11 条正则），落审计 injection.detected。

### 八、B7 Senta 来源证明（SDA-PRV-001）

`TextWatermarkProvider`（统计水印：头部零宽比特段 + 锚点冗余；置信度分母固定为期望长度；阈值 0.9，低置信度允许但标注）；
`OutputAttestation` + `AttestationSigner` + `AttestationVerifier`（Ed25519 签名信封，含内容哈希 / SDA 版本 / 决策 ID / 模型链类别 / 证据哈希 / 时间 / locale / key_id；验证四类失败：内容篡改 / 未知公钥 / 已撤销密钥 / 非法签名）；
`ContentCredentialProvider`（C2PA 适配器，协议预留）。
四类标签：SentaGenerated / SentaAssisted / SentaEdited / SentaDecisionRecord。内容哈希覆盖含零宽字符原文 —— 隐藏字符伪造被拦。

### 九、C 项全量验证（本轮实测）

- **安装**：`pip install -e ".[dev,pdf,docx]"` → `senta-sda-1.0.0` + pypdf / pytest-cov / ruff 全部就位。
- **测试**：**543 passed, 0 failed**（1.0.15 基线 360 → 543，差值 183；可核来源 173 项 = 新增 5 个测试文件 170 项【认证入网 24 + i18n 50 + 身份 30 + 纠偏与注入 38 + 来源证明 28】+ 语音缓存判据回归 3 项；另 10 项为开发中补入既有测试文件的用例，无版本控制历史故未逐项拆分）。
- **评估**：`senta evaluate` **54/54 通过（100%）**。
- **演示**：离线全链路通过，56 条审计事件。
- **serve 烟测**：health 200、openapi 200、93 路径（含全部新增端点）。
- **安全烟测**：`scripts/security_smoke.py` **38/38 通过**（真实 HTTP 链路，覆盖用户点名的全部场景：配对码单次使用/过期/错误锁定、签名错误、nonce 重放、时间戳超窗、设备撤销、密钥轮换、跨租户访问、管理员接口保护、四语言、X-Locale 覆盖、身份纠正、无效选项、矛盾条件、恶意证据、提示注入、签名篡改、未知公钥、已撤销签名密钥、水印低置信度、C2PA 状态、视觉跨类型合并）。

### 十、部署可移植性加固（1.0.16）

- **Dockerfile 提供可覆盖的构建源参数**：`PIP_INDEX_URL`（默认官方源，行为不变）+ `APT_MIRROR`（仅 full 镜像使用）。
  实测官方 PyPI 在部分网络下仅约 10 kB/s，国内镜像约 1.4 MB/s（130 倍差）——不提供覆盖参数时，构建会长时间挂起甚至被取消，
  表现为"镜像构建失败"而非"网络慢"。加参数后 lite 镜像 1 分钟内构建完成。
- **容器自检口径固化**：`GET /v1/health` 200 + `GET /openapi.json` 含 **93 条路径** + `GET /v1/enrollment/requests` 无凭据 401。
  旧 lite 镜像只有 77 条路径（缺 1.0.16 新端点），正是靠这条口径发现的。
- 完整镜像 `sda:1.0.16-full`（tesseract OCR + faster-whisper + ffmpeg）提供 `PRELOAD_WHISPER=1` 预热开关，运行期可离线转写。
- **修复 full 镜像 OCR 永久降级（F-65，真实能力缺陷）**：OCR 需 tesseract 二进制（系统包）**与** Pillow（pip 解析尺寸/像素）二者齐备，
  但 `pyproject.toml` 从未声明 Pillow 依赖、`Dockerfile.full` 只装 `.[pdf,docx,speech]` —— 容器里 tesseract 与 eng/chi_sim 语言包都齐备、
  93 条路径正常，OCR 却每次都 `degraded=True`。新增 `vision = ["pillow>=10.0"]` extras 并让 full 镜像装 `.[pdf,docx,speech,vision]`。
  修复后容器内实跑：`engine=tesseract`、`degraded=False`、7 个区域、识别出文本 `name,price；venue,800`。
  **教训：镜像里"装了两样东西"不等于"能力可用"——能力依赖是合取关系，必须实跑能力本身，而不是只看依赖列表。**
- **双镜像容器实测**：`sda:1.0.16-lite`（202 MB）health 200 / openapi 200 / 93 路径 / 管理面无凭据 401；
  `sda:1.0.16-full`（1.17 GB）health 200 / 93 路径 / tesseract 5.5.0 + eng/chi_sim/osd / ffmpeg 7.1.5 / faster-whisper 1.2.1 /
  OCR 实跑成功；语音转写链路在容器内正确降级并给出可操作提示（模型未缓存 + HF_ENDPOINT 镜像建议）。
- **修复语音转写在已预热环境仍永久降级（F-66，真实能力缺陷）**：`WhisperEngine.available()` 原以 `snapshot_download(local_files_only=True)`
  的"全量快照完整"为判据，而该 API 要求 README.md/.gitattributes 等**推理并不需要**的文件也在缓存里；faster-whisper 预热只下载
  config.json/model.bin/tokenizer.json/vocabulary.txt —— 于是"模型明明在盘上"却被判为不可用，语音链路永久走降级分支。
  改为按**推理必需文件**判定（`_REQUIRED_FILES = ("config.json", "model.bin")`）：遍历快照目录，优先返回必需文件齐备的快照；
  都不齐备则返回最新快照并显式报"缓存不完整 + 缺哪些文件"。修复后容器内实跑（重建镜像复验）：`available=True`、`engine=faster-whisper`、`degraded=False`、`segments=1`，真实演示音频转出文本「But it is 12 hours including insurance.」。
  补 3 项回归测试锁定判据（最小缓存可用 / 缺必需文件不可用 / 无缓存给出镜像提示）。
  **教训：可用性判据要按"推理真正必需什么"来写，不能照抄第三方库的全量完整性 API——它要求的文件比推理所需多得多。**

### 十一、双包交付

- **归档包** `SDA-1.0.16-Commercial-Ready-2026-10-24.zip`：保持八层分类目录（00_导读与目录 / 01_源代码 / 02_测试 / 03_锚点文档 / 04_配置与部署 / 05_演示产物 / 06_数据快照 / 07_历史归档），供归档与评审。
- **标准可运行包** `sda-runtime/`（目录形态，权威）+ `sda-runtime.zip`（等价压缩副本，便于传输）：senta / tests / config / pyproject / README / .env.example / docker-compose / docker / scripts / docs —— `pip install -e ".[dev,pdf,docx]"` 即可运行。
- **31 份文档在双包中 31/31 覆盖且内容逐字节一致**（SHA-256 逐份核对，不是只看文件名）；归档导读层含完整总结报告。
- 三个文件由 `scripts/build_packages.py` 一键构建（可复现）。


## 2026-10-24 · 1.0.15 租户隔离全路由收口 + 最终端到端演示（SDA-DATA-003 / 验收项 8，Feature-complete SDA 1.0）

- **租户隔离沿实体归属链全路由收口（D-080）**：此前仅 `/v1/projects` 校验租户，决策/计划/证据/画像/审议/微调/自动化/备份等子资源端点全部"裸奔"（持他租户 ID 即可读写）。新增 `deps.ensure_project_tenant` 唯一收口点，九个路由共 40+ 端点沿"实体文档 project_id → project.tenant_id == X-Tenant-Id"链强制校验：decisions（12 端点）、execution（9）、evidence（5）、profiles（9）、deliberations（11）、context_files（8）、automations（4）、finetune（11）、projects 补 conversations/messages/compress/context（4）。跨租户一律 403 且响应体不回显资源 ID（不泄露存在性）；同租户放行做对照组防"永远 403"假阳性。
- **修复微调归属被状态机覆盖（D-080 配套）**：`FinetuneDataset/FinetuneJob` 增加 project_id 字段；`DatasetManager.add_samples` 与 `JobManager._sync/cancel` 原用 `docs.save(..., None, ...)` 把项目归属冲成全局——加样本/同步/取消后项目再也查不到自己的数据集与任务（租户隔离在微调链上失效）。终态审计 `finetune.succeeded/cancel` 现带 project_id 归因（可按项目回放）；`list` 增加 project_id 过滤。
- **修复确定性业务 ID 跨租户碰撞**：dataset_id = hash(name+task)、job_id = hash(dataset_id+base_model) 均改为哈希纳入 project_id——原实现下两租户同名数据集得到同一业务 ID，`get_by_business_id` 只返回最后保存者，等于互相覆盖（静默数据损坏 + 跨租户读取通道）。
- **微调 API 项目作用域与列表可见性**：create/submit 接受 project_id（先过租户闸）；get/cancel 经归属链校验（任务校验直查文档不经 `get`——授权必须先于副作用，跨租户请求不得推进 provider 状态机）；列表可见性 = 本租户项目 + 部署级共享（project_id=None），他租户与已删项目不可见。
- **回执自描述**：`ExecutionReceipt` 增加 plan_id 字段（回执本就归属计划；此前 get_execution 无法解析归属链）。`POST /approvals/{id}/decide` 补租户校验（审批经 plan_id 归属）。
- **导入端点软删语义**：`POST /decisions/import` 对已软删项目允许导入（删除→再导入的恢复 roundtrip 语义），但文档必须存在且租户匹配——跨租户导入仍 403。
- **设备/连接器保持部署级共享**（记录在案的口径）：设备与连接器是部署级基础设施，不按租户隔离，其审计事件全局归属；隔离面 = API Key + 权限范围。演示 6b 相应拆"项目级审计"与"部署级审计"两行呈现。
- **最终端到端演示（1.0.15）**：cmd_demo 接入四个新阶段——4b 撤销与复盘（T99 撤销留痕 + expected 快照复盘）、5d 微调数据管线（三任务格式/坏样本整体拒绝/确定性切分/版本锁定/Mock 状态机/产物注册）、5e 硬件设备（synthetic 读数/fault 注入留痕/中风险确认门/幂等重放/设备即连接器）、6b 租户隔离与审计总览（项目级 + 部署级双口径）。cmd_demo 抽取 7 个阶段 helper，圈复杂度 43 → 11（对齐代码库既有区间）。
- **测试**：360 passed（+14 租户隔离：跨租户 403 覆盖决策/计划/证据/画像/审议/自动化/备份/微调八链 + 同名数据集防碰撞 + 归属不被状态机覆盖 + 缺省租户兼容）；评估 54/54（引擎 30 + 子系统 24）；离线演示通过（审计 56 条，微调/设备/撤销/复盘/租户事件齐备）；本轮触碰文件 lint 全净。
- **SDA 1.0 十八项验收条件全部通过，标记 Feature-complete。**

## 2026-10-23 · 1.0.14 评估案例扩充至 54：决策引擎 30 + 子系统回归 24（SDA-DEP-003）

- 决策引擎案例 22 → 30（`senta/evaluation/cases.py`）：新增五维加权全覆盖、硬约束下界（op ">="）淘汰、完全并列确定性决胜、两次评估可复现（同推荐同 reproducible_hash）、无变化模拟不谎报（changed=False）、权重变化模拟如实报告（changed=True 且推荐翻转）、双软约束累积惩罚、全淘汰+阻断未知仍给 gather_info 路径。
- 新增期望类型与拆分（降低 run_evaluation 复杂度）：reproducible / simulate_no_change / simulate_reports_change；检查逻辑拆为 `_check_result_shape`（只看本次产物）+ `_check_dynamic`（复现性/情景/自决分支需再跑引擎）。
- 案例数据表达重构：`_opt/_hard/_soft/_unknown` 辅助构造，把 30 个案例的选项/约束压成短行（顺带清净该文件既有 40+ 超长行）。
- 新增 `senta/evaluation/subsystem_cases.py` 子系统回归案例 24 个（每案例一套全新内存内核/API 客户端，互不污染）：微调 9（dialogue 末条/preference 相同/空 label/坏行行号/切分确定性与 seed 敏感性/样本不足拒训/版本锁定/产物不自动生效+metrics synthetic/状态机）、硬件 6（synthetic 读数+步进确定性/fault 注入留痕/未连接 503/确认门/幂等重放/设备即连接器）、执行治理 4（撤销留痕/running 不可撤/复盘快照回写检索/不存在 404）、连接器 3（invoke 审计字段完整/幂等重放可辨/compensate 审计）、租户 2（列表按租户过滤/缺省 default 兼容）。
- `senta/evaluation/__init__.py` 合并两套案例为统一报告（total/passed/pass_rate/failures/categories）；`senta evaluate` 输出分类明细。
- 测试：346 passed（+3 评估锁定：全通过/案例数/子系统覆盖与分类计数）；评估 54/54（引擎 30 + 子系统 24）；离线演示通过（审计 51 条）；评估包 lint 全净。

## 2026-10-23 · 1.0.13 验收补缺：任务撤销与结构化复盘 + 连接器调用审计 + 租户隔离（SDA-AGT-003 / SDA-CON-004 / SDA-DATA-003 / 验收项 7/8/12/13）

- 任务撤销（验收项 12，`senta/kernel.py` revoke_task + `senta/domain/execution.py`）：TaskStatus 新增 REVOKED（与 CANCELED 的停止条件触发区分）；仅 pending/blocked/awaiting_approval/approved 可撤（常量 REVOCABLE_TASK_STATUSES），running 不可撤（已产生副作用只能走补偿路径）→ ConflictError；PlanTask 新增 revoke_reason/revoked_by，撤销必留痕（reason 缺省"用户撤销"、actor=revoked_by 落 task.revoked 审计），绝不禁默撤销。
- 结构化复盘（验收项 12，Retrospect 实体 + create_retrospect/list_retrospects）：expected 快照自 DecisionResult 生成（option_id/reasons/risks/reproducible_hash）——防止事后改写预期；actual_outcome/actual_result/observations/metrics/lessons/rating 落 retrospect 文档；经 retrospect_ids 只追加回写决策上下文（不改原结果）；audit retrospect.created。`POST /decisions/{id}/review` 由布尔 reviewed 升级为结构化 retrospect 落库（既有测试断言同步升级）。
- 连接器调用审计（验收项 13，`senta/api/routers/connectors.py`）：invoke 后审计 `connector.invoked`（status/attempts/idempotent_replay/scopes）、compensate 后审计 `connector.compensated`——外部副作用出口审计不可缺位；幂等重放在审计中显式可辨。
- 租户隔离（验收项 8，`senta/api/routers/projects.py` + deps.get_tenant）：X-Tenant-Id 头优先缺省 "default"（与限流 key 同源）；create_project/list_projects 按租户过滤；get/patch/delete 跨租户一律 403 且不泄露资源是否存在；kernel.list_projects 支持 tenant_id 过滤参数。
- API 补缺（验收项 7）：新增 `GET /projects/{project_id}/decisions`（项目决策列表）；新增 `POST /plans/{plan_id}/tasks/{task_id}/revoke`、`POST|GET /decisions/{decision_id}/retrospect(s)`。
- 测试：345 passed（+10 验收补缺：撤销 3/复盘 2/连接器审计 2/租户隔离 1/API 全流程 2）；评估 22/22；离线演示通过（审计 51 条）；本轮触碰文件（kernel/context/projects/execution/decisions/test_acceptance_gaps/test_api）lint 全净（含既有 30+ 超长行与未用 import 清理）。

## 2026-10-23 · 1.0.12 硬件 Connector 与 Device API（SDA-CON-003）

- 新增 `senta/domain/device.py` 硬件领域模型：Device（kind/transport/status/capabilities/connection 拓扑/权限范围/风险等级/fault 注入）、DeviceReading（quality=ok/degraded/synthetic——演示数据绝不冒充真实采集）、DeviceCommand（pending→acked/failed 状态机 + 回执）；常量 COMMAND_STATUSES。
- 新增 `senta/connectors/hardware.py`：HardwareConnector 协议（connect/disconnect/read/execute，真实串口/HTTP/GPIO 实现同一协议）；MockHardwareConnector 确定性模拟传输（读数=基线+步进可复现；fault=offline/error→DeviceUnavailableError、degraded→quality=degraded；未列名设备按内容哈希兜底基线）；HardwareBridge 设备桥（注册/连接/读数/指令 + 落库 + 审计）。
- 治理语义（指令与普通连接器完全同链，不另起一套）：指令一律经 ToolInvoker——权限范围校验 → 外部执行开关（competition 下内置模拟设备 provider=internal 豁免）→ 风险确认门（gate 中风险需 approved）→ 超时/重试/幂等（idempotency_key 重放不二次执行）→ 回执 → compensate 补偿；读数 LOW 风险免确认但落 device_reading 可查，失败读数留痕审计后抛 503。
- 设备即连接器：每台设备自动注册 `hw-{device_id}` 清单进同一 ConnectorRegistry（`GET /v1/connectors` 可见硬件能力，不泄露密钥）；运行时状态以活设备对象为唯一真相，docs 为注册真相，`_save_device` 同步（修复故障注入改副本不生效的双份存储缺陷）。
- 新增 `senta/api/routers/devices.py`（挂载 /v1/devices，8 端点）：列表/详情/连接/断开/读数/指令/读数历史/指令历史；新增 DeviceUnavailableError（code=device_unavailable → 503）并接入两处状态映射。
- 默认注册三台模拟设备（env-sensor 温湿度 / gate-controller 闸机 / display 推荐屏）；比赛串口/传感器具体映射归 CMP-004，经 register_device 通用入口增删，不写死在核心。
- 测试：335 passed（+23 硬件：模拟传输 8/设备桥治理链 10/Device API 5）；评估 22/22；离线演示通过（审计 51 条）；lint 全净（含清理 connectors 包既有未用 import 与前向注解）。

## 2026-10-23 · 1.0.11 微调数据管线：三任务格式 + 数据集版本锁定 + 任务状态机与产物注册（SDA-MOD-004）

- 新增 `senta/domain/finetune.py` 微调领域模型：Message / FinetuneSample（dialogue/preference/classification 三任务字段）/ FinetuneDataset（version = 样本内容哈希列表的 stable_hash）/ FinetuneHyperparams / FinetuneArtifact / FinetuneJob（提交即锁 dataset_version，D-063）；常量 FINETUNE_TASKS/CHAT_ROLES/JOB_STATUSES/TERMINAL_JOB_STATUSES。
- 新增 `senta/finetune/formats.py`（D-062）：三种任务格式校验（dialogue 末条须 assistant、preference chosen≠rejected、classification 双非空）；estimate_text_tokens/estimate_tokens（中文按字、其余 4 字符≈1 token，仅统计不参与训练）；to_jsonl/parse_jsonl（坏行整体拒绝并报行号——静默跳过坏行等于给训练投毒）；批量校验带样本序号定位。
- 新增 `senta/finetune/dataset.py` DatasetManager：CRUD（task 合法 + train_ratio∈[0.5,1.0) 校验）、add_samples（task 不一致或格式非法整体拒绝不留半成品 + 自动补 sample_id）、import_jsonl、split（split_seed 参与排序键的确定性切分，同 seed 同内容同切分、验证集至少 1 条）、export_jsonl（train/valid/all）、stats（条数/token/分布）。
- 新增 `senta/finetune/jobs.py`：FineTuneProvider 协议（submit/status/cancel，与模型网关适配器同构，真实供应商按同协议接入）；MockFineTuneProvider 确定性状态机（D-065：submit→第 1 次 status→running、第 2 次→succeeded；fail_after 注入 failed；metrics 恒带 synthetic=True，绝不伪造真实训练指标）；JobManager：提交闸（样本 < 8 拒训，宁缺毋滥）、版本锁定、审计（finetune.submit/cancel/终态转换，同步幂等无重复审计）、cancel 终态 ConflictError。
- 产物语义（D-064）：artifact 只注册不自动生效——任务 succeeded 仅登记 model_name/base_model/dataset_version，接入生产模型路由需显式改配置，微调成功绝不静默改写运行期行为。
- 新增 `senta/api/routers/finetune.py`（挂载 /v1/finetune，require_api_key）：POST/GET /datasets、GET /datasets/{id}（带 stats）、POST /datasets/{id}/samples、POST /datasets/{id}/import、GET /datasets/{id}/export?split=、POST/GET /jobs、GET /jobs/{id}、POST /jobs/{id}/cancel；全部走统一 ok() 信封 + SDAError→HTTP 状态映射。
- `senta/api/app.py` 装配 app.state.dataset_manager/job_manager；config 可选 finetune.fail_after 注入 Mock 故障（故障演练开关）。
- 测试：312 passed（+31 微调：格式校验 8/数据集 8/任务生命周期 9/API 端到端 6）；评估 22/22；离线演示通过（审计 51 条）；新增文件 lint 全净。

## 2026-10-23 · 1.0.10 生产部署验证：存储路径派生 + 实例级备份恢复 + 上线检查单（SDA-DEP-004）

- 修复 Docker 卷数据不落盘的部署缺陷（D-057）：`create_storage` 在 db_url/object_dir 缺省或为空串时一律由 `storage.data_dir` 派生（db = {data_dir}/sda.db，对象 = {data_dir}/objects）；`config/production.yaml` 改为只设 data_dir（空串触发派生），Docker 经 `SDA_DATA_DIR=/data` 注入即全库落卷，不再依赖进程 CWD。
- 新增 `senta/ops/backup.py` 实例级热备/恢复（D-058）：`senta backup`（sqlite 在线备份 API + 对象目录 + manifest 含库 SHA-256/schema 版本）、`senta verify-backup`（哈希 + 版本兼容性校验）、`senta restore --dry-run`（只校验）/实恢复（自动留存原库 `.pre-restore-<时间戳>`）；恢复前占用探测（服务未停即拒绝）；备份版本高于代码已知版本拒绝恢复。
- 修复 WAL 自洽性缺陷（D-060，F-33/F-34）：`SqliteDocuments/SqliteKV` 所有写操作（save/delete/set）与迁移完成后执行 `wal_checkpoint(TRUNCATE)`——主库文件始终自洽，文件级备份/恢复/复制拿到完整状态；杜绝"最后连接退出时自动检查点把旧 WAL 重刷进主库抹掉恢复成果"与"恢复后新连接 disk I/O error"两类故障；新增 `SqliteStorageAdapter.close()`（停服/恢复前关闭缓存连接）。
- 观测端点限流豁免（D-061）：`/v1/health` 与 `/v1/metrics` 不进限流计数——监控抓取永不被限流阻断，保证故障时可观测性先于业务恢复。
- 治理环境变量（生产运维无需改 YAML）：`SDA_RATE_LIMIT_ENABLED/RPM`、`SDA_ALERTING_ENABLED/ERROR_THRESHOLD/WINDOW_SECONDS/COOLDOWN_SECONDS/WEBHOOK_URL`、`SDA_TENANT_HEADER` 接入 `_ENV_MAP`；`.env.example` 与 `docker-compose.yml` 同步；清理 base.yaml 未实现的 `burst` 死配置。
- 重写 `docs/DEPLOY-final.md` 为上线操作手册：环境变量清单、上线检查单（启动前/启动后 30 分钟/回滚触发条件）、备份恢复演练步骤与五种保护机制、告警响应 runbook、已知限制。
- 测试：281 passed（+19 生产验证：路径派生 4/生产启动与健康监控 2/备份恢复演练 7/Docker 契约静态校验 2/环境变量清单 1/治理 env 覆盖 1）；评估 22/22；离线演示通过（审计 51 条）。

## 2026-10-23 · 1.0.9 部署治理：滑动窗口限流 + 错误告警 + 版本化数据库迁移（SDA-DEP-002）

- 新增 `senta/governance/ratelimit.py`：RateLimiter 滑动窗口（deque 时间戳，窗口内请求数达限即拒），key 优先租户头（X-Tenant-Id）缺省按客户端 IP；RateLimitResult 带 allowed/limit/remaining/retry_after_seconds（最早请求滑出窗口的等待值）；非法 limit/window 构造期拒绝。
- 新增 `senta/governance/alerting.py`：AlertManager 按 kind 各自滑动窗口计数，达阈值触发一次性 Alert（cooldown 内同 kind 不重复）；sink 锁外执行——审计 ops.alert 事件（不可删改）+ 错误日志 + 可选 webhook，任何通道失败只记日志不抛，不拖垮主链路；alerts()/error_counts() 可查询。
- 新增 `senta/storage/migrations.py`：Migration(version, name, up_sql, down_sql) + MigrationRunner 维护 schema_migrations 表；显式 BEGIN/COMMIT、失败 ROLLBACK 抛 MigrationError 不留记录；migrate 幂等（已应用版本跳过、可指定 target）、rollback 严格逆序；注册校验（版本必须递增）；SDA_SCHEMA_SQL 版本 1 initial_documents_kv_schema。Sqlite 存储构造即 migrate 并暴露 migration_status()。
- API 装配（`senta/api/app.py`）：app.state.rate_limiter/alert_manager/record_error；trace_middleware 限流检查（429 + 统一错误信封 + Retry-After 头 + X-Trace-Id）、未捕获异常与 5xx 记错误；SDAError 处理器新增 rate_limited→429 映射。
- `config/base.yaml`：api.tenant_header；新增 server.rate_limit{enabled,requests_per_minute} 与 server.alerting{enabled,error_threshold,window_seconds,cooldown_seconds,webhook_url}（默认关闭，行为不变）。
- `/health` 增加 migration{current_version,latest_version,pending}；`/metrics` 增加 rate_limit（含 enabled）、alerts{enabled,active,error_counts}、migration。
- 新增 `RateLimitExceededError`（code=rate_limited, retryable=true）。
- 结构清理：create_app 复杂度超标（C901）——治理装配与中间件提取为模块级 `_wire_governance`/`_install_trace_middleware`/`_record_request_error`，行为不变。
- 测试：262 passed（+24 治理：限流 5/告警 6/迁移 6/存储集成 2/API 5）；评估 22/22；离线演示通过（审计 51 条）。

## 2026-10-23 · 1.0.8 多维模型路由：token/费用/延迟/能力/隐私/预算 + 决策留痕（SDA-MOD-008）

- 新增 `senta/models/router.py`：
  - RoutingCandidate（priority/privacy/cost_per_1k_tokens_cny/latency_hint_ms/token_limit/supports）；
  - ModelRouter.decide：硬过滤（能力不支持/隐私 local_only/token 上限/估算费用超剩余预算，出局理由留痕）+ 线性评分（priority×100 − 费用×50 − 延迟×0.002，同名按字典序保证确定性）；
  - RouteDecision：chosen/chain/rejected（含原因）/scores/估算费用与延迟/reasons——路由"为什么选它"完整可复现；
  - 实测延迟观测 observe(adapter, latency_ms) 滚动窗口平均，无实测回退静态提示。
- ModelGateway 集成：`_route_chain` 返回（注册名, 适配器）链（路由候选按注册名配置，适配器类名是协议名，观测/记账必须对得上）；路由决策进 on_call 记录（record["routing"]）；注册名与类名并存时记 adapter_ref 可对账；成功后回填实测延迟；月度费用预算按"已用+本次估算"投影校验（BudgetExceededError）；无合格候选显式降级静态路由（decision.degraded + fallback_used）。
- 工厂 `models.routing` 配置构建路由器（candidates 列表 + privacy_policy + latency_window）；未列出的已注册适配器自动补默认候选（注册即用）；无 routing 配置 → 传统能力路由（行为不变）。
- 修复 MockAdapter.chat 未命中脚本返回 None 导致 TypeError 的潜在缺陷（契约承诺"安全降级文本"，实现补上）。
- 测试：239 passed（+21 路由：费用优先/延迟优先/priority 压费用/token 上限过滤/隐私过滤/预算过滤/能力过滤/实测延迟改路由/决策留痕/无候选降级/确定性/网关决策记录/延迟回填/预算投影报错/预算路由到便宜候选/工厂自动补候选/无配置兼容/显式适配器不走路由/降级路径）；评估 22/22。

## 2026-10-23 · 1.0.7 多供应商真实模型适配器与审议混合池（SDA-MOD-007 / SDA-DEL-008）

- 新增 `senta/models/anthropic.py`：AnthropicAdapter（Messages 协议，与 OpenAI 兼容协议并列的第二家真实供应商证明）：
  - 端点 /v1/messages；鉴权 x-api-key + anthropic-version（2023-06-01）；
  - system 提示为顶层字段（从 messages 抽出合并）；max_tokens 必填；
  - 视觉为 image block（base64 source + media_type），不用 image_url；
  - 无 embedding / speech 端点：显式抛 ModelUnavailableError（不静默冒充能力）。
- `senta/models/openai_compat.py` 新增 speech_to_text（/audio/transcriptions，base64 data URL 解码为 multipart 文件上传）。
- 重写 `senta/models/factory.py`：`models.providers` 列表多供应商装配（protocol 分发 openai_compat/anthropic）、`${ENV_VAR}` 密钥从环境变量解析、配置不完整（缺密钥/未知协议）→ 跳过该适配器并把原因挂到 `gateway.skipped_providers`（不静默崩溃，其余适配器照常工作）、旧式单适配器配置（models.enabled + base_url）兼容映射、`deliberation_pool` 透传。
- ModelGateway 增加 deliberation_pool 参数与 skipped_providers 属性（调用方可见）。
- 审议编排器 `_model_pool()`：混合模型池 = deliberation_pool 显式配置 > 全部非人格适配器（真实优先）+ 人格适配器 > mock；`_pool_timeout`：真实适配器 60s / 人格 Mock 10s。并行语义不变：单分支失败/超时只记该分支，绝不静默改路由冒充其他模型（allow_fallback=False 保持）。
- 测试：218 passed（+20 多供应商：httpx.MockTransport 双协议载荷/鉴权头断言、结构化约束注入、视觉图像块、embed 端点、speech 上传解码、Anthropic 无 embed/speech 显式报错、构造期缺密钥报错、HTTP 错误统一转 ModelUnavailableError、工厂多供应商/环境变量解析/跳过留痕/旧式兼容/池透传、审议混合池优先真实适配器/显式池覆盖/单分支故障不静默改路由/全真实池产出共识）；评估 22/22。

## 2026-10-23 · 1.0.6 真正的向量检索后端（SDA-DATA-001）

- 新增 `senta/context/retrieval.py`：
  - VectorIndex：条目（index_id/text/dim/model/created_at/text_sha256）经 DocumentRepository 持久化（kind="vector_index"），写穿缓存；search 返回余弦相似度结果；
  - HybridRetriever：向量经 `gateway.embed` 产生（mock 网关下为确定性伪向量，离线可复现）；文档向量按 text_sha256 防陈旧；线性融合 `vector_weight*cosine + (1-vector_weight)*bigram_jaccard`；向量不可用（无 embedding 适配器/调用失败）→ 显式降级 bigram_fallback 并记 meta.degraded 与原因，不静默；
  - `default_retriever(gateway, kernel, vector_weight=0.6)` 默认装配。
- ContextManager 增加 retriever 参数（默认 HybridRetriever()）；`retrieve` 委托检索器，新增 `retrieve_detailed`（记 last_retrieval_meta）；assemble 第 3 步改用 retrieve_detailed，manifest 新增 "retrieval" 字段（backend/vector_weight/degraded/query/count）使检索行为可复现。
- 删除级联：kernel.delete_project 清理清单加 "vector_index"；存储层 `_doc_internal_id` 接受 index_id 键；删除用 internal_id → index_id 回退链。
- API：projects 压缩与上下文端点装配 default_retriever(gateway, kernel)。
- 测试：198 passed（+16 检索：余弦/索引读写/持久化/防陈旧/混合语义胜出/降级显式/装配/级联删除/SQLite 隔离/API）；评估 22/22。

## 2026-10-23 · 1.0.5 语音转写适配器：时间段/词级时间结构化（SDA-EVID-003）

- 新增 `senta/evidence/speech.py`：
  - WhisperEngine：faster-whisper 本地引擎封装（CPU int8，tiny 默认，`SENTA_WHISPER_MODEL`/`SENTA_WHISPER_MODEL_DIR`/`SENTA_WHISPER_LANG` 可覆盖）；延迟加载；可用性预检 = 依赖可导入 + 模型已缓存（离线环境不触发下载）；进程级共享单例 shared_engine（ctranslate2 同进程重复加载会累积资源卡死）；
  - WhisperSpeechAdapter：时间段 + 文本 + 词级时间戳（word_timestamps）；语言自动探测并记 language_probability；beam_size=1 确定性推理；不开 vad_filter（silero VAD 需联网下载，违背离线确定性原则）；
  - 能量预检 `_audio_probe`（av 解码，与 whisper 同一解码器）：RMS < 0.002 判数字静音 → 空转写不走模型；不可解析输入（无法打开/无音频流/无有效帧）→ 显式降级不进模型；
  - GatewaySpeechAdapter：经 ModelGateway.speech_to_text 结构化调用（SpeechAnalysisResult 校验 + 重试 1 次 + 失败降级本地）；
  - SpeechAnalyzer 混合编排：本地转写为唯一主干；网关结果仅 meta.gateway_transcript 留档；本地失败时网关非 mock 结果才兜底；mock 占位永不充当证据主干；双失败 → 空转写 + degraded + 原因链。
- 新增 schema：SpeechWordSpec / SpeechSegmentSpec / SpeechAnalysisResult（`senta/evidence/schemas.py`）。
- ModelRequest 增加 audio 字段（base64 data URL 列表）；ModelGateway.speech_to_text 与 vision 对齐（结构化参数 + 重试 + degrade_to），语音不走缓存（音频内容不在缓存键）。
- MockAdapter.speech_to_text 升级为确定性结构化占位（2 段 + 词级时间，provider=mock 标记）。
- 摄取：EvidenceIngestor 默认装配 default_speech_analyzer；音频证据 regions 为单个 transcript 区域，时间段细节进 extraction_meta.segments；转写不可用时 extracted_text 留空（不写占位文本污染事实候选），degrade_reason 显式记录，用户可经 API PATCH 提交人工转写。
- 摄取结果 analysis 摘要新增 degrade_reason 字段。
- 演示：`senta demo` 新增 5c 音频证据结构化阶段（espeak 合成录音 → 引擎/语言/时长/段/词 + 首段文本 + 说话人分离声明）。
- pyproject：新增 optional extra `speech = ["faster-whisper>=1.0"]`。
- 测试：182 passed（+23 语音：引擎探测/真实英文转写/词级时间/静音预检/损坏降级/空输入报错/能量探针/Mock 结构/网关结构化/网关不可用降级/混合主干与双失败/摄取入库/降级无假事实/类型探测/SQLite 隔离/API 上传）；评估 22/22。

## 2026-10-23 · 1.0.4 视觉结构化：OCR 引擎 + 版面/表格/图表/流程图/视觉关系（SDA-EVID-002）

- 新增 `senta/evidence/ocr.py`：OcrEngine 封装 tesseract CLI（词级坐标 + 置信度 TSV）；语言自动探测（eng 默认、chi_sim 已装则 eng+chi_sim）；二进制缺失/输出异常显式报错（含安装提示），不静默返回空结果。
- 重写 `senta/evidence/vision.py`：
  - TesseractVisionAdapter：OCR 词按行分组 → 行级文本块；OCR 把长直线当"空词"返回 → 框线聚类成网格（横线按 y、竖线按 x、相交并查集成组）→ 词按中心归单元格 → 二维表格（≥2×2 且 ≥3 非空单元格才判定）；
  - 图表：下采样墨迹连通块（RLE + 并查集，纯 Python）按标签密度分图表/嵌入图片；图表内列投影提取柱条（bar 关系 + height_rank），轴细列排除；
  - 流程图：连通块内投影签名（≥2 高柱 + 间隙中部连接线）→ shape 区域 + connector 关系；柱状图因轴在底部边缘不被误判；
  - 视觉关系：题注关系（caption_of）、label/bar/connector 关系随区域落库；
  - GatewayVisionAdapter：经 ModelGateway.vision 结构化调用（VisionAnalysisResult 校验、重试 1 次、失败降级本地版面）；
  - VisionAnalyzer 混合编排：OCR 为主 + 视觉模型为辅，IoU ≥0.3 判重不并入，模型失败记 meta.gateway_error 不阻塞 OCR；default_vision_analyzer 为默认装配。
- 新增 `senta/evidence/schemas.py`：VisionRegionSpec / VisionAnalysisResult（模型输出必须过 pydantic 校验）。
- ModelGateway.vision 扩展结构化参数（json_schema/validator/max_retries/degrade_to），与 chat 对齐；视觉不走缓存（图片内容不在缓存键内，防止不同图片错配）。
- MockAdapter.vision 升级为覆盖 text_block/table/chart/flowchart 与关系的确定性结构化结果，离线链路可跑通全结构。
- EvidenceObject 增加 extraction_meta（引擎/语言/降级原因/计数）；register_evidence 支持透传；EvidenceIngestor 图片路径改走 analyze_detailed，摄取结果新增 analysis 摘要（engine/degraded/tables/charts/relations）。
- API：证据上传/提取默认装配混合视觉分析；GET 证据返回 regions（含 table/relations）与 extraction_meta。
- 演示：`senta demo` 新增 5b 图片证据结构化阶段（OCR 引擎信息、表格 2×2、柱状图 3 柱与高度排名、题注关系、事实候选）。
- 测试：159 passed（+21 视觉：引擎探测/TSV 解析/缺失报错/行级文本块/框线表格/柱状图关系/流程图形状与连接/题注/降级不静默/网关结构化与降级/Mock 结构/混合合并去重/图片摄取/SQLite 隔离/API 上传）；评估 22/22。

## 2026-10-23 · 1.0.3 用户画像服务和 API（SDA-CONV-003）

- 新增 `senta/conversation/profile.py`：ProfileService（画像项 CRUD、五类分层、软删除/恢复、editable 锁定、营销授权门禁）+ 保守规则提取（一句一层、否定守卫、归一化去重、每消息上限 3）+ ProfileExtractor（模型优先、规则兜底，与 Extractor 同构）。
- 治理语义：营销使用默认关闭；创建/PATCH 直接置真一律 400，必须走专用授权端点并留审计；AI 推测与未知项不得授权营销；删除为软删除可恢复，审计保留全部历史。
- 管线挂接：ConversationPipeline 增加 profile_service；用户消息自动抽取画像候选（默认用户 `U-{project_id}`，项目即租户），ChatReply 增加 profile_changes；未装配服务时静默跳过。
- 新增画像 API：`POST/GET /v1/projects/{id}/profile/items`、`GET /v1/projects/{id}/profile`、`GET/PATCH/DELETE /v1/profile/items/{id}`、`POST .../restore`、`POST .../marketing-authorization`、`POST /v1/conversations/{id}/profile/extract`。
- 领域模型：`UserProfileItem.confidence` 增加 [0,1] 边界（与 ExtractionItem 一致）。
- 恢复兼容：io/data.py 恢复主键链增加 item_id（优先于 decision_id）；画像项 project_id 双写（存储列 + 文档本体）。
- 演示：`senta demo` 新增 3c 画像阶段（对话抽取 → 分层摘要 → 推测项禁营销门禁 → 专用授权 → 软删除/恢复）。
- 测试：138 passed（+19 画像：CRUD/五类/置信度边界/营销门禁/软删除恢复/editable/规则提取含否定/去重/管线挂接/SQLite 隔离/备份恢复/API roundtrip 与门禁）；评估 22/22。
- 修复：画像创建 API 未透传 marketing_use_allowed 导致门禁被绕过（F-14，测试暴露）。
- 修复：画像审计事件 project_id=None 不随项目导出/审计链回放（F-16，与审议编排模式对照发现）——_audit 改为携带项目 ID，新增审计事件项目隔离测试（137→138）。

## 2026-10-23 · 1.0.2 任务范围纠正（无代码改动）

- 用户画像服务/API、OCR/版面/表格/图表/视觉关系结构化、语音转写适配器、真正的向量检索、限流/监控/告警/数据库迁移与回滚、多供应商真实模型适配器、真实多模型并行调用、token/费用/延迟多维路由、微调数据格式/接口/训练数据管理、完整服务器部署与生产环境验证：从"1.1/1.2 待办"移回 Phase 1 SDA 1.0 必完成范围（D-025）。
- 硬件拆分：硬件 Connector 与 Device API 归 SDA 1.0（SDA-CON-003）；比赛硬件串口与传感器映射归 CMP-004（D-026）。
- 状态措辞统一为："SDA Core MVP + SDA-DEL 已完成，SDA Feature-complete 1.0 仍在开发。"
- TASKS 删除"1.1 待办"段，新增剩余必完成项顺序清单；SDA-DEL 已交付部分未重写。

## 2026-10-20 · 1.0 Anchor Baseline

建立完整 SDA 1.0 锚点体系；确认 Senta App 与 Senta.im 为后续阶段；确认比赛为 SDA Profile；纳入长上下文、倾向聊天、多模态视觉证据、幻觉抑制、决策链、多次自决、感性/理性分离、用户画像、Agent、连接器、自动化、导入导出、token 优化、服务器部署和局部微调。

## 2026-10-22 · 1.0.0 SDA 1.0 代码交付

- 落地 `senta/` 全部分层：core（ID/时间/错误/事件/哈希/版本/配置）、domain（实体）、conversation、context、evidence、decision、governance、models、connectors、automation、agent、io、api、evaluation、cli。
- 决策引擎纯规则可复现：硬约束（缺失数据只标记不淘汰）、min-max 软权重、维度别名（cost→budget）、确定性并列决胜、第三方案（combine/stage/pilot/gather_info）、情景模拟、六分支多次自决 + 多数票综合。
- ModelGateway：能力标签路由、fallback、缓存、token 预算、结构化输出校验重试与降级；MockAdapter（离线）+ OpenAICompatAdapter（供应商不进业务层）。
- 治理：追加式审计、五类标记校验、风险分级确认门（中高风险任务默认需审批）、competition Profile 阻断真实外部执行（内置 mock 豁免但仍走确认门）。
- API：`/v1` 全路由 + X-API-Key + trace 中间件 + SDAError 状态码映射。
- 交付物：`senta/cli.py`（demo/evaluate/serve）、`docker/Dockerfile`、`docker-compose.yml`、`scripts/dev.sh|test.sh`、根 `README.md`。
- 测试：99 passed；评估 22/22。
- 已知缺口（1.1）：画像 API、OCR、语音转写、向量检索、限流/告警/DB 迁移、硬件串口。

## 2026-10-23 · 1.0.1 群体决策审议子系统（SDA-DEL）

- 新增 `senta/domain/deliberation.py`：9 个领域对象（PerspectiveProfile/ModelAssignment/Deliberation/DeliberationRound/PerspectiveResponse/ConflictSet/DissentReport/ConsensusResult/DeliberationAuditEvent）；合成视角与真实用户画像严格区分，禁止人口统计推测。
- 新增 `senta/deliberation/`：三轮并发编排（一轮隔离→二轮互审→三轮反方/事实/约束/风险/用户利益角色审查）+ 程序化综合（共识度/分歧/少数意见恒保留/共同盲点/条件敏感性）；ThreadPoolExecutor + future 超时；取消恢复与重复运行幂等（确定性 response_id + 行内覆盖）；全失败规则引擎兜底降级。
- 新增 `senta/models/persona_mock.py`：确定性人格 Mock 模型池 persona_a/b/c（离线可复现，不同维度权重产生真实分歧）。
- ModelGateway：显式适配器指定 + allow_fallback=False（单模型失败不冒充其他模型）；并发 RLock；缓存键纳入适配器名。
- 新增审议 API：`POST /v1/decisions/{id}/deliberations`、`GET /v1/deliberations/{id}`、`POST .../run|cancel|synthesize`、`GET .../dissent|audit`、`GET/POST/PATCH/DELETE /v1/perspectives`。
- 修复：SQLite 存储 filters JSON path 引号缺陷（F-09）；枚举 str() 误用导致 R3 空任务（F-10）；恢复运行重复行（F-11）；人格 Mock 约束读取（F-12）。
- 测试：119 passed（+18 deliberation 单测 + 2 审议 API 测试）；评估 22/22；演示新增 3b 审议阶段。
