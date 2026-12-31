# Senta D Agent 2.0 · 部署与验收手册（2026-11-07 修复版）

> **适用范围**：全栈包（根目录同时含 `backend/` 与 `frontend/`）的 Docker 部署。
> 客户入口为 `senta.api.hosted:create_hosted_app`，前端与 API 同源，健康检查 `/api/client/health`。
>
> **诚实边界**：本手册只描述「把包起起来并验证持久化」的步骤。它**不等于**生产上线证明，
> 也不覆盖真实供应商联调、压测、SLA、多实例原子配额、OS 级沙箱、常驻调度等未启用能力。
> 本次修复没有部署服务器、没有调用收费 API、没有使用任何真实供应商密钥。

---

## 1. 旧编排为什么不能照用（本次修复对照）

| # | 旧状态 | 问题 | 本次修复 |
|---|---|---|---|
| 1 | `docker-compose.yml` 里 `build.context: ..` + `dockerfile: docker/Dockerfile` | 该路径不存在（只有 `backend/docker/` 目录），且旧镜像仅启动 `senta serve` 框架后端，**不含前端同源静态页** | 改用包根目录 `Dockerfile`，`dockerfile: Dockerfile`，同源 `create_hosted_app` |
| 2 | 未注入 `DATABASE_URL` / `SENTA_LOCAL` | `customer_config()` 在无 `DATABASE_URL` 且未显式 `SENTA_LOCAL=1` 时**拒绝启动**，容器会直接崩 | compose 明确注入两者，`backend/.env.example` 给出二选一说明 |
| 3 | 根 `Dockerfile` 未给 `/data` 授权 | 非 root `senta` 用户无法写 SQLite 卷，本地模式启动即失败 | 创建 `/data/objects` 并 `chown`，`USER senta` 前有写权限 |
| 4 | 生产 MySQL 写在主 compose 的 profile 服务里，用 `${MYSQL_PASSWORD:?}` | Compose **先插值整份文件再决定启用哪些服务**，本地模式即使不启用 profile 也会在解析期报 `required variable ... missing`，`docker compose up` 直接失败 | 拆到 `docker-compose.mysql.yml` 叠加文件，主文件零必填插值 |
| 5 | 备份路径不一致 | `SDA_OBJECT_DIR` 未被 `load_config` 识别，`senta backup` 派生出 `./data/objects`，而客户 app 实际写 `/data/objects`，**备份包漏掉证据原件** | `senta/core/config.py` 的 `_ENV_MAP` 增加 `SDA_OBJECT_DIR` 映射 |
| 6 | 无备份 / 重启验收步骤 | 无法确认卷持久化与令牌签名种子是否保留 | 本手册第 9、10 节给出可执行验收清单 |

---

## 2. 三种部署形态

| 模式 | 数据库 | 适用 | 启动命令 | 是否宣称生产可用 |
|---|---|---|---|---|
| **A 本地/评估** | 容器内 SQLite（`/data` 卷） | 本机体验、功能核验、离线演示 | `docker compose up --build` | **否**，单进程 SQLite，明确标注 |
| **B 生产 · 外部 MySQL** | 运维托管的 MySQL | 推荐生产形态 | `docker compose up --build -d` | 是（仍需真实密钥与运维备份） |
| **C 生产 · 容器化 MySQL** | compose 内 `mysql:8.4` | 单机/评估性生产拓扑 | `docker compose -f docker-compose.yml -f docker-compose.mysql.yml up --build -d` | 是（同上） |

> 模式 A 必须显式 `SENTA_LOCAL=1`；模式 B/C 必须**清空** `SENTA_LOCAL` 并填 `DATABASE_URL`。
> 三者都为空时服务按设计拒绝启动，见第 11 节。

---

## 3. 前置条件

- Docker 27+ 与 Compose v2.20+（本次静态校验环境：Docker 27.5.1 / Compose v2.33.0）。
- 全栈包根目录同时存在 `backend/` 和 `frontend/`；所有 `docker compose` 命令在 **`backend/` 目录**下执行。
- 生产形态还需：一个可连通的 MySQL 实例（模式 B）或 `.env` 中的数据库密码（模式 C），以及服务端注入的 `DEEPSEEK_API_KEY` / `KIMI_API_KEY`（可选，留空则模型能力如实不可用）。
- 主机端口 `${PORT:-3000}` 未被占用。

---

## 4. 环境变量清单

仅列客户容器入口实际读取的变量；旧框架 `senta serve` 的变量见 `.env.example` 下半段。

| 变量 | compose 默认值 | 读取方 | 说明 |
|---|---|---|---|
| `DATABASE_URL` | 空 | `customer_config()` | 生产 MySQL 连接串，如 `mysql://user:pass@host:3306/senta`。**有值即走 MySQL** |
| `SENTA_LOCAL` | 空 | `customer_config()` | 仅当值为 `1` 时走单机 SQLite；与 `DATABASE_URL` 二选一 |
| `SDA_DB_URL` | `sqlite:////data/senta.db` | `customer_config()` / `load_config` | 四斜杠 = 绝对路径 `/data/senta.db`，落在 `sda-data` 卷 |
| `SDA_OBJECT_DIR` | `/data/objects` | `customer_config()` / `load_config`（本次新增映射） | 证据原件目录，必须落在卷内 |
| `PORT` | `3000` | uvicorn / healthcheck | 容器内端口与宿主机映射端口一致 |
| `SENTA_FRONTEND_DIR` | `/app/frontend` | `create_hosted_app()` | 根 Dockerfile 已内置，通常无需覆盖 |
| `DEEPSEEK_API_KEY` | 空 | `config/base.yaml` 的 `${...}` 插值 | 供应商密钥，服务器注入 |
| `KIMI_API_KEY` | 空 | 同上 | 供应商密钥，服务器注入 |
| `SENTA_MONTHLY_ALLOWANCE_CNY` | `100` | `customer_config()` | 部署侧保守预算默认值，**不是账单承诺** |
| `SENTA_DAILY_TASKS` | `12` | `customer_config()` | 匿名工作区每日任务上限 |
| `MYSQL_DATABASE` / `MYSQL_USER` | `senta` | 仅模式 C | 叠加文件中使用 |
| `MYSQL_PASSWORD` / `MYSQL_ROOT_PASSWORD` | 无（`:?` 必填） | 仅模式 C | 漏设即拒绝启动 |

> `.env` 中同名变量只应定义一次。`.env.example` 已把旧框架段的 `SDA_DB_URL`、
> `DEEPSEEK_API_KEY`、`KIMI_API_KEY` 注释掉，避免「后值覆盖前值」把数据写到 `/app` 相对路径。

---

## 5. 模式 A：本地 / 评估（SQLite）

```bash
cd backend
cp .env.example .env          # 保持 SENTA_LOCAL=1，DATABASE_URL 留空
docker compose config         # 静态校验，应无报错
docker compose up --build
```

`.env` 关键项：

```dotenv
DATABASE_URL=
SENTA_LOCAL=1
SDA_DB_URL=sqlite:////data/senta.db
SDA_OBJECT_DIR=/data/objects
PORT=3000
```

服务就绪后：`http://127.0.0.1:3000/` 打开客户工作区，`/api/client/health` 返回 200。
**不要**把这一模式称为生产可用或承诺多进程原子锁。

---

## 6. 模式 B：生产 · 外部 MySQL（推荐）

```bash
cd backend
# 编辑 .env：
#   SENTA_LOCAL=            （必须清空）
#   DATABASE_URL=mysql://<user>:<pass>@<host>:3306/<db>
#   DEEPSEEK_API_KEY=...  KIMI_API_KEY=...   （由服务器/密钥管理注入）
docker compose config
docker compose up --build -d
docker compose logs -f sda
```

`customer_config()` 检测 `DATABASE_URL` 有值后走 MySQL 存储，并写入令牌签名种子；
不再依赖容器临时磁盘。数据库账号需具备建表/读写权限，具体规格见 `docs/DATABASE-final.md`。

---

## 7. 模式 C：生产 · 容器化 MySQL（叠加文件）

```bash
cd backend
# .env 中额外设置：
#   MYSQL_PASSWORD=<强密码>
#   MYSQL_ROOT_PASSWORD=<强密码>
#   DATABASE_URL=mysql://senta:<MYSQL_PASSWORD>@mysql:3306/senta
#   SENTA_LOCAL=（清空）
docker compose -f docker-compose.yml -f docker-compose.mysql.yml config
docker compose -f docker-compose.yml -f docker-compose.mysql.yml up --build -d
```

叠加文件用 `${VAR:?}` 做 fail-fast：**漏设密码时命令直接报错退出**，不会以空密码起库。
`sda` 通过 `depends_on: mysql (service_healthy)` 等待数据库就绪。

---

## 8. 密钥注入红线

- 真实供应商密钥**只**从 `.env` 或服务器密钥管理注入；`.env` 不提交、不进交付压缩包。
- 本仓库的 `.env.example`、`docker-compose*.yml`、`config/base.yaml` 里只有 `${VAR}` 占位，没有真实值。
- 前端不直连供应商、浏览器不保存密钥（见 [CONTRACT.md](CONTRACT.md)）。
- `customer_config()` 从持久化存储中取/生成 `senta:customer-signing-seed:v1`，据此派生
  `api_key` / `token_secret` / `pepper`。**这意味着 `/data` 卷（或生产库）一旦丢失，
  所有已签发的匿名令牌都会失效**——备份策略必须覆盖它，见第 10 节。
- 本次工作没有使用、也没有虚构任何真实供应商密钥或财务数据。

---

## 9. 启动与重启验收清单

按顺序执行，逐项确认后再谈「可用」：

| # | 检查 | 命令 / 方法 | 期望 |
|---|---|---|---|
| 1 | 编排静态校验 | `docker compose config` | 无 `required variable` 等报错 |
| 2 | 构建成功 | `docker compose up --build -d` | 镜像构建无失败层 |
| 3 | 容器健康 | `docker compose ps` | `sda` 为 `healthy`（有 `start_period 20s`） |
| 4 | 健康检查端点 | `curl -fsS http://127.0.0.1:${PORT:-3000}/api/client/health` | HTTP 200 |
| 5 | 首页与静态资源 | `curl -fsS -o /dev/null -w '%{http_code}' http://127.0.0.1:${PORT:-3000}/` | 200；浏览器打开无脚本异常 |
| 6 | 失败即拒绝 | 清空 `DATABASE_URL` 且不加 `SENTA_LOCAL=1` 后重启 | 启动抛 `RuntimeError`，**不静默降级** |
| 7 | **重启验收** | 在前端创建项目/草稿 → `docker compose restart sda` → 重新打开前端 | 项目与草稿仍在 |
| 8 | **卷持久验收** | 同上后 `docker compose down`（**不要加 `-v`**）→ `docker compose up -d` | 数据仍在；`-v` 会删卷，属预期数据清除 |
| 9 | 模型能力如实性 | 未注入密钥时发起需模型的任务 | 明确降级/不可用提示，不伪造供应商结果 |

> 第 7、8 项同时验证了「签名种子随卷保留」：若卷丢失，匿名凭据会失效且无法找回。

---

## 10. 备份与恢复

### 10.1 本地 SQLite 模式（模式 A）

`senta backup` 是**实例级整库热备**（sqlite 在线备份 + 对象目录 + manifest）。
容器内未安装 `senta` 控制台脚本，用 `python -m senta.cli`：

```bash
docker compose exec sda python -m senta.cli backup --out /data/senta-backup-YYYYMMDD.tar.gz
docker compose exec sda python -m senta.cli verify-backup /data/senta-backup-YYYYMMDD.tar.gz
# 恢复前先 dry-run，正式恢复会自动留存原库副本：
docker compose exec sda python -m senta.cli restore /data/senta-backup-YYYYMMDD.tar.gz --dry-run
```

`docker compose exec` 会继承 `sda` 的 `environment`，因此 CLI 读到的
`SDA_DB_URL` / `SDA_OBJECT_DIR` 与主服务一致。**这正是本次修复 `_ENV_MAP` 的原因**：
修复前 CLI 会把对象目录派生为 `./data/objects`，备份包静默漏掉证据原件。

备份包请拷出容器（`docker compose cp sda:/data/xxx.tar.gz ./`）另存，不要只留在卷里。

### 10.2 生产 MySQL 模式（模式 B/C）

`senta backup` **明确只支持 sqlite 后端**，在 MySQL 下会抛
`BackupError("实例级备份仅支持 sqlite 后端", {"backend": "mysql"})`——这是**预期行为，不是缺陷**。

生产数据库备份由运维侧负责，至少覆盖：
- MySQL 实例的逻辑/物理备份（`mysqldump`、云厂商快照等，按既有运维规范执行）；
- 模式 C 的 `mysql-data` 卷、以及所有模式的 `sda-data` 卷（含签名种子与证据原件）；
- 定期做一次**恢复到隔离环境**的演练，验证备份可用，而不是只检查文件存在。

> 本手册不虚构 MySQL 备份脚本细节，也不声称已完成生产备份演练。

---

## 11. fail-closed 说明与常见报错

`customer_config()` 的这段逻辑是**刻意的安全设计，请勿"修正"掉**：

```python
if db_url:                          config["storage"] = {"backend": "mysql", ...}
elif os.getenv("SENTA_LOCAL") == "1": config["storage"] = {"backend": "sqlite", ...}
else: raise RuntimeError("云端客户服务需要持久化 DATABASE_URL，拒绝回退到临时容器磁盘")
```

| 现象 | 原因 | 处理 |
|---|---|---|
| 启动抛 `云端客户服务需要持久化 DATABASE_URL` | `DATABASE_URL` 与 `SENTA_LOCAL` 都为空 | 二选一：填 `DATABASE_URL`，或显式 `SENTA_LOCAL=1`（仅限本地） |
| `error while interpolating ... required variable MYSQL_PASSWORD is missing` | 用了叠加文件但没设密码 | 生产必填，按第 7 节设置；本地模式不要叠加该文件 |
| 容器反复重启、日志有 SQLite 写入错误 | `/data` 卷属主不对 | 确认使用本次修复的根 `Dockerfile`（已 `chown` 给 `senta`） |
| 首页 200 但模型任务报不可用 | 未注入供应商密钥 | 如实降级；按第 8 节注入密钥，**不要**改成 Mock 冒充 |
| 未登录时清理浏览器会丢失匿名工作区 | 只有匿名凭据，未绑定账号 | 登录邮箱或内测码可跨设备恢复；本机账户按规格设备绑定，清理后需重新注册 |

---

## 12. 残留风险与未覆盖事项

- 未做生产服务器部署、真实供应商联调、压测或长期运行验收；本手册的命令只做到本地可启动与静态校验。
- 模式 A 是单进程 SQLite，不提供多进程原子锁；`SENTA_MONTHLY_ALLOWANCE_CNY` / `SENTA_DAILY_TASKS` 是单进程内的保守默认值，跨实例需宿主侧原子额度控制。
- 未启用：原生实时语音、完整区域路由、OS 级安全沙箱、真实外部执行与通知、常驻自动化、真实微调、完整管理后台（管理面默认休眠）、生产级多实例备份演练。
- 匿名凭据不跨设备、不可找回；签名种子丢失会导致已签发令牌失效。
- `docs/` 下 `*-final.md` 是原包历史声称，不代表本次验证结果；当前状态以本手册与根目录 README 为准。

---

## 13. 本次不做的事

按授权边界，本次修复**没有**：重复全量重查、制作项目书 / 硬件方案 / 60 秒宣传片 / 正式商业文件、
部署服务器、调用收费 API、使用或虚构真实供应商密钥与财务数据、上传共享资料库。
