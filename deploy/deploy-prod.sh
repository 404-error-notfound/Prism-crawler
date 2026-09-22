#!/usr/bin/env bash
# 生产部署入口：等价于 deploy/deploy.sh prod <action>
# 逻辑全部在 deploy.sh 中维护，本脚本仅做转发
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$ROOT_DIR/deploy/deploy.sh" prod "${1:-restart}"
