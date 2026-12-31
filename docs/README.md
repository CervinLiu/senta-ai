# 文档索引

这些文档来自项目的实际迭代记录，保留了写作时的版本边界。文中出现的 `CURRENT-STATUS.md`、`*-final.md` 等旧锚点属于历史文件，不在本仓库中；当前状态以根目录 [README](../README.md) 为准。

| 文档 | 内容 |
|---|---|
| [PRD](PRD.md) | 产品定义、目标用户、功能模块、非目标与验收标准 |
| [API](API.md) | 服务端接口、信封契约、认证与错误码 |
| [CONTRACT](CONTRACT.md) | 前端与后端的客户合同：登录、项目、对话、决策、导出 |
| [DATABASE](DATABASE.md) | 数据模型、存储后端与迁移说明 |
| [DEPLOY](DEPLOY.md) | 三种部署形态、环境变量、备份与重启验收 |
| [PROVIDERS](PROVIDERS.md) | DeepSeek / Kimi 适配、请求格式与能力状态 |
| [FEATURES](FEATURES.md) | 2.0.0 功能矩阵与实现/预留边界 |
| [TESTING](TESTING.md) | 前端契约检查与浏览器走查记录 |
| [openapi.json](openapi.json) | 机器可读的 OpenAPI 描述 |

## 读文档的顺序

第一次接触这个项目，先读根目录 README 的“这是什么”和“为什么这样设计”，再看 [PRD](PRD.md)。要自己部署，直接看 [DEPLOY](DEPLOY.md)。要改代码，先看 [CONTRACT](CONTRACT.md) 和 [API](API.md)，再看 `backend/senta/` 下对应模块。

## 历史说明

项目经历过 1.0.16 → 1.0.17 → 2.0.0 → 2.0.1 → 2.0.2 的迭代，部分文档里会提到已经不再存在的文件、测试数字或“已上线”声明。那些是当时的记录，不代表现在的状态。遇到冲突时，以代码和根目录 README 为准。
