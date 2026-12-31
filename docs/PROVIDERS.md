> 本文档写于 2026 年 11 月的迭代过程，保留当时的文件名、测试数字与状态描述。部分旧锚点（如 `CURRENT-STATUS.md`、`*-final.md`）已不在本仓库中；当前状态以根目录 [README](../README.md) 与 [文档索引](README.md) 为准。

# Senta D Agent 2.0 · 供应商接入说明

## 前端身份

前端不得显示底层供应商名、模型名或路由分支。用户侧统一显示：`Senta D Agent 2.0`。

## 后端能力映射

- 语音输入：使用现有 `isolation.voice` 豆包通道；密钥通过 `SDA_ISOLATION_VOICE_DOUBAO_APP_ID`、`SDA_ISOLATION_VOICE_DOUBAO_TOKEN`、`SDA_ISOLATION_VOICE_DOUBAO_CLUSTER` 注入。
- 主聊天：使用 `models.providers` 中的 OpenAI-compatible 适配器，可配置 Kimi 和 DeepSeek 两个候选；业务层只调用 `ModelGateway`，不直接引用供应商。
- 路由：通过 `SDA_MODEL_PROVIDERS` 注入 JSON 数组，适配器名、端点、模型名和密钥引用均在服务端配置；密钥用 `${ENV_VAR}` 形式解析。

## 示例（不含真实密钥）

```json
[
  {
    "name": "kimi",
    "protocol": "openai_compat",
    "base_url": "https://your-kimi-endpoint/v1",
    "api_key": "${SDA_KIMI_API_KEY}",
    "chat_model": "kimi-k3.1-pro"
  },
  {
    "name": "deepseek",
    "protocol": "openai_compat",
    "base_url": "https://api.deepseek.com",
    "api_key": "${SDA_DEEPSEEK_API_KEY}",
    "chat_model": "deepseek-flash"
  }
]
```

## 验证边界

没有完整的 Kimi endpoint/key 和豆包 app_id/token 时，只能完成配置解析、MockTransport 协议测试和离线回归；不能诚实地宣称真实供应商联调已通过。真实密钥不进入 ZIP、Git、README 或前端源码。
