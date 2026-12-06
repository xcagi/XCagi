#!/usr/bin/env bash
# 一键：拉生产 env → 起 MODstore 日更栈（Mac 主跑）
# 用法：bash xc/scripts/dev/bootstrap_modstore_daily_local.sh
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
export MODSTORE_DEPLOY_ROOT="${MODSTORE_DEPLOY_ROOT:?Set MODSTORE_DEPLOY_ROOT to the installed MODstore distribution}"

log() { printf '[bootstrap-daily] %s\n' "$*"; }

log "1/2 从服务器拉 env（SMTP / 凭证 → gitignore 文件）"
bash "${MODSTORE_DEPLOY_ROOT}/scripts/pull_prod_env_for_local.sh"

log "2/2 启动 MODstore :${MODSTORE_PORT:-8788} 日更栈"
MODSTORE_DAILY_FORCE_RESTART="${MODSTORE_DAILY_FORCE_RESTART:-1}" \
  bash "${SCRIPT_DIR}/run_modstore_daily_local.sh"

log "可选：bash xc/scripts/dev/trigger_digest_now_local.sh"
