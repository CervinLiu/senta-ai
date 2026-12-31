#!/usr/bin/env bash
# 全量测试 + 评估案例集 + 比赛离线演示（CI 可重复）。
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== pytest =="
python3 -m pytest tests/

echo "== 评估案例集 =="
python3 -m senta.cli evaluate

echo "== competition 离线演示（内存存储，不落库） =="
python3 -m senta.cli demo --memory --out /tmp/sda_demo_out
