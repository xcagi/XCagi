#!/usr/bin/env bash
# 安装官网 + market + MODstore 自动更新 cron，默认保留独立管理端 FHD 更新任务。
#
# 用法（服务器 root）:
#   bash /root/成都修茈科技有限公司/MODstore_deploy/scripts/install-site-auto-update-cron.sh
#
# 环境变量:
#   XCMAX_CRON_INTERVAL      默认 */10（每 10 分钟）
#   XCMAX_REMOVE_FHD_CRON    默认 0；仅显式 1 退役 FHD 更新任务
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &>/dev/null && pwd)"
AUTO_SCRIPT="${XCMAX_AUTO_SCRIPT:-${SCRIPT_DIR}/xcmax-site-auto-update.sh}"
LOG="${XCMAX_DEPLOY_LOG:-/var/log/xcmax-site-auto-update.log}"
INTERVAL="${XCMAX_CRON_INTERVAL:-*/10}"
MARKER="# xcmax-site-auto-update"

if [[ ! -f "$AUTO_SCRIPT" ]]; then
  echo "[err] 未找到: $AUTO_SCRIPT" >&2
  exit 1
fi
chmod +x "$AUTO_SCRIPT"

touch "$LOG"
mkdir -p /var/lib/xcmax-site-auto-update

case "${XCMAX_REMOVE_FHD_CRON:-0}" in 0|1) ;; *) echo '[err] XCMAX_REMOVE_FHD_CRON must be 0 or 1' >&2; exit 64 ;; esac
TMP="$(mktemp -d)"
trap 'rm -rf -- "$TMP"' EXIT
if ! LC_ALL=C crontab -l >"$TMP/current" 2>"$TMP/error"; then
  if ! grep -q '^no crontab for ' "$TMP/error"; then
    cat "$TMP/error" >&2
    exit 1
  fi
fi
awk -v remove_fhd="${XCMAX_REMOVE_FHD_CRON:-0}" '
  /xcmax-site-auto-update/ { next }
  remove_fhd == 1 && /fhd-auto-update\.sh/ { next }
  { print }
' "$TMP/current" >"$TMP/next"

{
  cat "$TMP/next"
  echo "# ${MARKER}"
  echo "${INTERVAL} * * * * ${AUTO_SCRIPT} >> ${LOG} 2>&1"
} | crontab -

echo "[ok] cron 已安装: ${INTERVAL} ${AUTO_SCRIPT}"
echo "[ok] 日志: ${LOG}"
crontab -l | grep -E 'xcmax-site|fhd-auto' || true
