#!/usr/bin/env bash
# 标准可运行包快速自检：安装 → 测试 → 启动 → 健康探测。
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m pip install -e ".[dev,pdf,docx]"
python3 -m pytest tests/ -q
python3 -m senta.cli evaluate
python3 -m senta.cli demo
python3 scripts/security_smoke.py
echo "== 标准可运行包自检完成 =="
