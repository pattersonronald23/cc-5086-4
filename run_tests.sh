#!/usr/bin/env bash
# 运行顺序换挡全部回归用例（标准库 unittest，无需安装依赖）。
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
python3 -m unittest discover -s tests -v "$@"
