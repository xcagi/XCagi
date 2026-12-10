#!/usr/bin/env bash
# Keep Electron's pinned installer and checksum validation authoritative.
set -uo pipefail
log_file="$(mktemp)"
trap 'rm -f "$log_file"' EXIT
for attempt in 1 2 3; do
  : >"$log_file"
  node node_modules/electron/install.js 2>&1 | tee "$log_file"
  status=${PIPESTATUS[0]}
  if (( status == 0 )); then
    exit 0
  fi
  if (( attempt == 3 )) || ! grep -Eqi 'HTTPError:.*(408|429|500|502|503|504)|ETIMEDOUT|ENETUNREACH|ECONNRESET|EAI_AGAIN|ECONNREFUSED|ENOTFOUND' "$log_file"; then
    exit "$status"
  fi
  delay=$((attempt * 10))
  echo "[warn] Electron download hit a transient network failure; retry ${attempt}/3 in ${delay}s" >&2
  sleep "$delay"
done
exit 1
