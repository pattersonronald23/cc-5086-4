#!/usr/bin/env bash
# 顺序换挡项目图形入口启动脚本（零第三方依赖，仅需 Python 3.10+）。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
exec python3 gui.py "$@"
