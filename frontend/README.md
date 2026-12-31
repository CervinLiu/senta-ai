# TestWeb（前端）

原生 JavaScript 静态页面，由后端同源提供，不需要单独的 Node 服务。

| 路径 | 页面 |
|---|---|
| `/` | 决策工作区：项目、对话、当前理解、结果 |
| `/beta/` | 独立普通聊天窗口，不走决策链 |
| `/api-settings/` | 账号自己的 OpenAI 兼容 API 设置 |
| `/ste/` | STE 执行入口：先看完整参数，再确认 |

界面支持简体中文、繁体中文、英文、日文四种语言，文案在 `i18n.js`。

## 本地检查

```bash
node --experimental-default-type=module frontend/contract-tests.mjs
node frontend/state-tests.mjs
```

这些是离线的契约与状态检查，不调用真实供应商。浏览器走查记录见 [docs/TESTING.md](../docs/TESTING.md)。

## 约定

- 浏览器不保存供应商密钥；个人 Key 只提交给服务端，由服务端加密保存。
- 草稿留在本机，提交后由服务端处理。
- 不展示隐藏思维链；只展示事实、偏好、推测、未知和可核对的依据。
