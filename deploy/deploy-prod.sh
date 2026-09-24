#!/usr/bin/env bash
# =============================================================================
# deploy-prod.sh — 生产环境部署入口（便捷包装，无独立逻辑）
#
# 用途：等价于执行 deploy/deploy.sh prod <action>。
#       全部部署逻辑在 deploy.sh 中维护，本脚本仅做转发，避免两处漂移。
#
# 用法：
#   deploy/deploy-prod.sh            # 生产发布（restart）
#   deploy/deploy-prod.sh status     # 查看生产环境状态
#   deploy/deploy-prod.sh stop       # 停机（维护时使用）
#
# 前置条件：同 deploy.sh（项目根目录需存在 .env.prod）。
# =============================================================================
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec bash "$ROOT_DIR/deploy/deploy.sh" prod "${1:-restart}"
