# sentα 客户 API 契约 · 2026-11-07

本契约描述当前同源客户工作区与原 SDA 的连接，不是通用 `/chat/completions` 前端。服务端秘密不返回客户。所有数据请求使用服务器签发的匿名 Bearer，身份与项目归属由签名主体决定；客户端 `X-Tenant-Id` 不得改写身份。

## 客户入口

| 操作 | API | 合同 |
|---|---|---|
| 创建/恢复匿名会话 | POST /api/client/bootstrap | 返回 access_token、refresh_token、user_id、capabilities；仅 read/write scope，无登录和会员 |
| 刷新凭据 | POST /api/client/refresh | refresh_token；持久族 generation 原子推进，重放撤销 |
| 能力状态 | GET /api/client/capabilities | models 是服务端验证状态，不以配置存在代替 verified |
| 健康检查 | GET /api/client/health | 不需凭据，2xx 表示应用健康，不证明每个模型有效 |
| 完整工作区 | GET /api/client/workspace/{project_id}?conversation_id=... | project、conversations、conversation_id、messages、decisions、results、evidence、profile、tasks、activity |
| 真实聊天 | POST /api/client/chat/{conversation_id} | content、locale、channel=rational/emotional、idempotency_key；202 返回任务，不代表模型已完成 |
| 真实比较 | POST /api/client/compare/{decision_id} | mode=quick/deep、locale、reasoning_effort=low/high、idempotency_key；必须先确认背景 |
| 任务状态 | GET /api/client/tasks/{task_id} | queued/running/cancel_requested/completed/failed/cancelled；stage 为真实阶段，无假进度 |
| 取消 | POST /api/client/tasks/{task_id}/cancel | 取消请求在安全阶段生效；已发出请求可能仍收费，不能立刻冒报取消完成 |
| 背景历史 | GET /api/client/decisions/{decision_id}/versions | 每项 version、context、version_log；不只返回编号 |
| 当前模型分析 | GET /api/client/decisions/{decision_id}/report | 只选当前 context_version 的 report，旧分析不冒充当前 |
| 原件下载 | GET /api/client/evidence/{evidence_id}/download | 带 Bearer 的 Blob 下载，非公开文件 URL |
| 画像开关 | PATCH /api/client/projects/{project_id}/preferences | 仅布尔 profile_enabled，持久保存；关闭不能删除用户本次明确偏好 |

同请求重放不会重复收费；同目标有不同内容请求在飞时，新内容必须明确拒绝并保留草稿，不得返回旧任务假装已接受。前端收到晚到比较结果只能刷新原项目当前版本，不能回写另一项目或旧背景。

## SDA 原业务入口

`/v2/projects`、项目 conversations/decisions/evidence、决策 context/understand/evaluate/versions/rollback/export/review、profile/items、计划与自动化路径沿用原框架合同。v1 为既有兼容面；API 内容版本以对应信封为准。

背景 PATCH 可编辑 problem、goals、preferences、constraints、options、unknowns、facts，不能修改 project_id、decision_id、internal_id、version、审计及状态字段。旧全对象 PATCH 中只读字段同值可忽略，不同值拒绝。创建决策的 conversation_id 必须属于同一项目。

工作区 `results` 每项用 `currentDecisionResult` 承载程序评分，并独立附 `analysis_summary`、`model_analysis`、`deliberation`、`usage`。前端必须展开这一字段，不能把其包装对象误当评分。背景改变后旧结果/分析失效；历史保留，不自动升级。

## 事实、指标与错误

用户陈述、机器提取、推断、未知和已确认背景分开。规则评分与相对支持度不是校准后的真实事件概率；无可比较数值或阻断未知时不伪造推荐。模型建议不得覆盖硬约束和程序评分。

错误使用原统一信封 `ok/data/error/trace_id/request_id/api_version`。超时、无效结构、权限、配额等错误明确展示；不得静默落到 mock 回复。失败调用仍记录可取得的 token 用量，服务预留和按费率估算的费用不冒充供应商账单。

## 外部能力边界

豆包、GLM、GeoIP 未配置；音频原件留存不等于转写。生产客户入口拒绝外部 execute/管理、设备、微调等未开放动作；原框架代码保留。自动化仅有结构化规则和手动 tick，不提供假常驻调度或假通知回执。真实发布、联调与模型成功状态分别以本次证据为准。
