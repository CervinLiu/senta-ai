> 本文档写于 2026 年 11 月的迭代过程，保留当时的文件名、测试数字与状态描述。部分旧锚点（如 `CURRENT-STATUS.md`、`*-final.md`）已不在本仓库中；当前状态以根目录 [README](../README.md) 与 [文档索引](README.md) 为准。

# DATABASE · SDA 1.0 数据设计

## 存储抽象

关系数据库保存实体和状态；对象存储保存原始文件/图片/音频；向量库保存可删除的检索索引；事件表保存审计；缓存保存可失效节点结果。第一实现可以 SQLite/PostgreSQL + 本地对象目录，但代码必须通过 StorageAdapter。

## 核心表/集合

`tenants`、`users`、`projects`、`project_members`、`conversations`、`messages`、`context_snapshots`、`memory_items`、`evidence_objects`、`evidence_regions`、`decisions`、`decision_versions`、`decision_branches`、`decision_results`、`scenarios`、`options`、`preferences`、`constraints`、`execution_plans`、`tasks`、`approvals`、`execution_receipts`、`automations`、`automation_runs`、`connectors`、`model_calls`、`audit_events`、`evaluation_cases`、`dataset_items`、`deletion_requests`。

群体决策审议（SDA-DEL）：`perspective_profiles`（合成视角，显式变量+维度权重，禁止人口统计推测）、`model_assignments`（角色/适配器/超时）、`deliberations`（含上下文快照）、`deliberation_rounds`、`perspective_responses`（含 FAILED/TIMEOUT/CANCELED 记录，不得删除）、`conflict_sets`、`dissent_reports`（preserved 恒 true、suppressed_count 恒 0）、`consensus_results`、`deliberation_audit_events`。响应主键为确定性 `{deliberation_id}-R{round}-{perspective_id或role}`，重复运行幂等覆盖。

图片证据结构化（SDA-EVID-002，1.0.4 交付）：`evidence_objects.regions` 每项含 region_id、kind（image/table/chart/flowchart/shape/text_block）、归一化 bbox [x,y,w,h]（0-1）、text、table（二维字符串数组，框线网格判定：≥2 行 ≥2 列且 ≥3 非空单元格）、relations（label/bar[bbox+height_rank]/connector[from+to+orientation]/caption_of）、confidence、source；`evidence_objects.extraction_meta` 记录 OCR 引擎（tesseract/gateway/none）、语言、词数、表格/图表/形状计数、pixel_analysis 与 degraded 降级原因——OCR 不可用时降级本地版面分析并在 meta 显式标注，不静默。

音频证据结构化（SDA-EVID-003，1.0.5 交付）：`evidence_objects.regions` 为单个 transcript 区域（bbox 全幅，text 为全文）；时间段结构在 `evidence_objects.extraction_meta.segments`：`[{start, end, text, speaker, confidence, words:[{start,end,word}]}]`（秒；词级时间戳在 words；speaker 引擎不支持为 null）；`extraction_meta` 另记录引擎（faster-whisper/gateway）、模型（Systran/faster-whisper-tiny 等）、语言与 language_probability、时长、词数、diarization（unsupported 表示不伪造说话人）、silence（能量预检判定无语音内容，非 degraded）与 degraded/degrade_reason——转写不可用时 extracted_text 留空，用户可 PATCH 提交人工转写。
用户画像（SDA-CONV-003，1.0.3 交付）：`user_profile_items`（item_id `UP-{user_id}-{4位}`；user_id；kind 五类分层 explicit_preference/stable_tendency/current_state/ai_inference/unknown；statement；source；confidence∈[0,1]；editable；deleted 软删除；marketing_use_allowed 默认 false，仅授权端点可置真）。画像项按 project_id 隔离（存储列 + 文档本体双写），随项目导出/删除/备份恢复；与 `perspective_profiles`（合成视角）严格区分。默认用户为项目派生 `U-{project_id}`（SDA 1.0 无账户体系）。

2.0.0（信封单轨 + 管理面预留 + 语音双供应商 + GeoIP）**无 doc schema 变更**：不新增/不改字段；仅新增审计事件类型 `admin.dormant_rejected` / `admin.access_granted` / `ops.geoip_update_failed`，以及运行时文件 `data/geoip/GeoLite2-Country.mmdb`（不入 Git，随实例备份）。备份口径不变。

## 留存原则

每条事实/偏好/推断都有 `source_ids`、`confidence`、`created_by`、`valid_from/to`、`status`。用户可导出和删除；删除要处理原文、派生摘要、向量索引和缓存。决策编号和版本不可复用；事件不可静默覆盖。

## 编号

项目：`P-{年}-{6位}`；决策：`D-{项目号}-{4位}`；证据：`E-{项目号}-{6位}`；执行：`X-{项目号}-{6位}`；自动化：`A-{项目号}-{4位}`。自定义前缀允许配置但不能破坏全局唯一性。
