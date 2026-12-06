#!/usr/bin/env bash
# 部署全景仪表盘到公网 CVM。
#
# 从 XCAGI_DASHBOARD_ASSETS_ROOT 提供的发布目录部署，只打包公开文件清单。
# XCMAX_REMOTE_HOST 指定目标。XCAGI_DASHBOARD_REMOTE_DIR 默认 /var/lib/xcagi-dashboard。
# 如需同步市场前端页面链接，显式设置 MODSTORE_MARKET_DIST。
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ASSET_ROOT="${XCAGI_DASHBOARD_ASSETS_ROOT:?Set XCAGI_DASHBOARD_ASSETS_ROOT to the dashboard release}"
HOST="${XCMAX_REMOTE_HOST:?Set XCMAX_REMOTE_HOST to the deployment host}"
DEPLOY_USER="${DEPLOY_SSH_USER:-root}"
PORT="${DEPLOY_SSH_PORT:-22}"
REMOTE_DIR="${XCAGI_DASHBOARD_REMOTE_DIR:-/var/lib/xcagi-dashboard}"
MARKET_DIST="${MODSTORE_MARKET_DIST:-}"

log() { printf '[deploy-dashboard] %s\n' "$*"; }
fail() { log "ERROR: $*"; exit 1; }
[[ -n "${DEPLOY_SSH_PASSWORD:-${DEPLOY_PW:-}}" ]] || fail "请设置 DEPLOY_SSH_PASSWORD"
[[ "$HOST" =~ ^[[:alnum:]][[:alnum:].-]*$ && "$DEPLOY_USER" =~ ^[[:alnum:]_-]+$ && "$PORT" =~ ^[0-9]+$ ]] || fail "Invalid deployment host, user or port"
for directory in "$REMOTE_DIR" "$MARKET_DIST"; do
  [[ -z "$directory" || ( "$directory" =~ ^/[[:alnum:]_./-]+$ && "$directory" != / && "/${directory#/}/" != */../* ) ]] || fail "Invalid deployment directory"
done

TAR="$(mktemp /tmp/xcagi-dashboard-XXXXXXXXXX)"
trap 'rm -f "$TAR"' EXIT
REMOTE_TAR="/tmp/${TAR##*/}.tar.gz"
python3 "${SCRIPT_DIR}/../../app/fastapi_app/dashboard_assets.py" "$ASSET_ROOT" "$TAR"

REMOTE_SCRIPT=$(cat <<REMOTE_EOF
set -e
REMOTE_DIR="__REMOTE_DIR__"
MARKET_DIST="__MARKET_DIST__"
mkdir -p "\${REMOTE_DIR}/releases"
RELEASE=\$(mktemp -d "\${REMOTE_DIR}/releases/dashboard-XXXXXXXXXX")
trap 'rm -f "__REMOTE_TAR__"' EXIT
tar -xzf "__REMOTE_TAR__" -C "\${RELEASE}"
chmod -R a+rX "\${RELEASE}"
ln -s "\${RELEASE}" "\${RELEASE}.link"
mv -Tf "\${RELEASE}.link" "\${REMOTE_DIR}/current"

SNIP=/etc/nginx/snippets/xcmax-dashboard.inc.conf
cat > "\${SNIP}" <<'NGINX'
# XCMAX 全景仪表盘（须在市场 SPA location / 之前 include）
location = /XCAGI-Full-Pipeline.html {
    return 302 /xcmax-dashboard/XCAGI-Full-Pipeline.html\$is_args\$args;
}
location ^~ /xcmax-dashboard/ {
    alias __REMOTE_DIR__/current/;
    autoindex off;
    add_header Cache-Control "no-cache, must-revalidate" always;
    add_header X-Frame-Options "SAMEORIGIN" always;
}
NGINX
sed -i "s|__REMOTE_DIR__|\${REMOTE_DIR}|g" "\${SNIP}"

CONF=/etc/nginx/conf.d/xiu-ci.com.conf
if ! grep -q 'xcmax-dashboard.inc.conf' "\${CONF}"; then
  sed -i '/## CORP_SITE_HOME_BEGIN/i\\    include /etc/nginx/snippets/xcmax-dashboard.inc.conf;\\n' "\${CONF}"
fi

nginx -t
systemctl reload nginx

# 修补已部署 market 包里的旧仪表盘 URL（免全量 npm build）
if [[ -n "\${MARKET_DIST}" && -d "\${MARKET_DIST}/assets" ]]; then
  find "\${MARKET_DIST}/assets" -name '*.js' -type f -print0 2>/dev/null | while IFS= read -r -d '' f; do
    if grep -q 'XCAGI-Full-Pipeline.html' "\$f" 2>/dev/null; then
      sed -i 's|http://127.0.0.1:8765/XCAGI-Full-Pipeline.html#aibiz|/xcmax-dashboard/XCAGI-Full-Pipeline.html?embed=shell#aibiz|g; s|/XCAGI-Full-Pipeline.html#aibiz|/xcmax-dashboard/XCAGI-Full-Pipeline.html?embed=shell#aibiz|g' "\$f"
    fi
  done
fi

curl -sf -m 8 -o /dev/null -w "pipeline_http=%{http_code}\n" \
  -H 'Host: xiu-ci.com' https://127.0.0.1/xcmax-dashboard/XCAGI-Full-Pipeline.html -k
echo "[ok] dashboard at \${REMOTE_DIR}/current"
REMOTE_EOF
)
REMOTE_SCRIPT="${REMOTE_SCRIPT//__REMOTE_TAR__/${REMOTE_TAR}}"
REMOTE_SCRIPT="${REMOTE_SCRIPT//__REMOTE_DIR__/${REMOTE_DIR}}"
REMOTE_SCRIPT="${REMOTE_SCRIPT//__MARKET_DIST__/${MARKET_DIST}}"

/usr/bin/expect <<EXPECT_EOF
set timeout 300
if {[info exists env(DEPLOY_SSH_PASSWORD)] && \$env(DEPLOY_SSH_PASSWORD) ne ""} {
  set pw \$env(DEPLOY_SSH_PASSWORD)
} else {
  set pw \$env(DEPLOY_PW)
}

proc scp_up {local remote} {
  global pw
  spawn scp -o StrictHostKeyChecking=accept-new -P ${PORT} \$local ${DEPLOY_USER}@${HOST}:\$remote
  expect {
    -re "(?i)password:" { send "\$pw\r"; exp_continue }
    eof {}
  }
  catch wait result
  if {[lindex \$result 3] != 0} { exit [lindex \$result 3] }
}

proc ssh_run {cmd} {
  global pw
  spawn ssh -o StrictHostKeyChecking=accept-new -p ${PORT} ${DEPLOY_USER}@${HOST} \$cmd
  expect {
    -re "(?i)password:" { send "\$pw\r"; exp_continue }
    eof {}
  }
  catch wait result
  exit [lindex \$result 3]
}

scp_up {${TAR}} {${REMOTE_TAR}}
ssh_run {${REMOTE_SCRIPT}}
EXPECT_EOF

log "完成。验证: curl -sI https://xiu-ci.com/xcmax-dashboard/XCAGI-Full-Pipeline.html?embed=shell#aibiz"
