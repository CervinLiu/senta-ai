> 本文档写于 2026 年 11 月的迭代过程，保留当时的文件名、测试数字与状态描述。部分旧锚点（如 `CURRENT-STATUS.md`、`*-final.md`）已不在本仓库中；当前状态以根目录 [README](../README.md) 与 [文档索引](README.md) 为准。

﻿# Senta D Agent 2.0 集成测试报告

## 本次改动

1. 前端统一品牌为 `Senta D Agent 2.0`，不展示底层模型名、供应商名或路由分支。
2. 后端新增 `SDA_MODEL_PROVIDERS` JSON 环境变量入口，供应商密钥只支持 `${ENV_VAR}` 引用。
3. 保留现有豆包语音协议适配；补充 Kimi / DeepSeek OpenAI-compatible 配置模板，不把真实密钥写入源码或归档包。
4. 将后端实际使用的 `cryptography` 补入 `pyproject.toml` 运行时依赖。

## 测试结果

- 供应商配置专项：`2 passed`
- 模型、供应商、会话、云语音专项：`59 passed`
- 全量 pytest：已完成收集和执行，但 Windows 本地环境仍有 `11 failed`，退出码 `1`。
- 全量失败分类：路由注册巡检与当前运行装配不一致、POSIX 路径断言在 Windows 上不一致、符号链接沙箱测试受 Windows 文件系统策略影响、语音能量预检缺少可选 `av` 依赖。
- 这些失败不属于本次 `SDA_MODEL_PROVIDERS` 配置入口或前端品牌改动；专项测试覆盖的改动相关模块全部通过。

## 真实联调边界

本次未进行真实 Kimi、DeepSeek 或豆包账号联调：截图中存在敏感凭据，但没有将其复制进源码、配置、日志或 ZIP。真实联调需要在部署环境注入完整的 Kimi endpoint/key、DeepSeek key，以及豆包 app_id/token/cluster 后执行。

## 启动配置

参见 `.env.example` 和 `docs/SENTA_PROVIDER_INTEGRATION.md`。前端静态页面位于归档包的 `frontend/`，默认可离线演示；正式部署推荐前端只调用 SDA 后端代理，不在浏览器保存长期 API Key。
