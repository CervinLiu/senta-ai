# Senta Core（后端）

决策核心，Python 3.11+ / FastAPI / pydantic v2。产品说明、架构和快速开始见根目录 [README](../README.md)。

## 本地运行

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.lock.txt

export PYTHONPATH=.
export SENTA_LOCAL=1
export SDA_DB_URL=sqlite:///./data/senta.db
export SDA_OBJECT_DIR=./data/objects

python -m uvicorn senta.api.hosted:create_hosted_app \
  --factory --host 0.0.0.0 --port 3000
```

## 测试

```bash
pip install pytest
PYTHONPATH=. pytest -q
```

测试默认使用 mock 传输层，不调用真实供应商。需要额外依赖的用例会跳过。

## 目录

```
senta/api/          客户入口、路由、鉴权
senta/conversation/ 对话与澄清
senta/context/      背景、事实、偏好、约束
senta/decision/     候选、硬约束、评分
senta/deliberation/ 多轮比较、第三选择、版本
senta/evidence/     证据与来源
senta/models/       供应商适配层
senta/storage/      SQLite / MySQL
senta/connectors/   STE 等外部连接器
```

## 配置

供应商配置在 `config/base.yaml`，密钥只从 `DEEPSEEK_API_KEY` / `KIMI_API_KEY` 环境变量读取。仓库不保存真实密钥。未配置时模型能力显示为不可用，规则与结构化能力不受影响。

数据库二选一：本地设 `SENTA_LOCAL=1` 用 SQLite；生产设 `DATABASE_URL` 用 MySQL。两者都为空时服务拒绝启动，避免把数据写到临时磁盘。
