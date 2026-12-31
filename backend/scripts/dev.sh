#!/usr/bin/env bash
# 开发环境：安装依赖 → 跑测试 → 启动 dev Profile API。
set -euo pipefail
cd "$(dirname "$0")/.."

python3 -m pip install -e ".[dev,pdf,docx]"
echo "== 测试 =="
python3 -m pytest tests/
echo "== 启动 API (dev profile, Mock 模型) =="
exec senta serve --profile dev --host 127.0.0.1 --port 8000
