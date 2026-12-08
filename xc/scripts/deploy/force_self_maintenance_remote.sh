#!/usr/bin/env bash
# Remote helper: force one self-maintenance loop on CVM.
# Production MODstore listens on :9999/:9990 (not :8788).
set -euo pipefail
FHD_PORT="${1:?fhd_port}"
REASON_FILE="${2:?reason_file}"
TOKEN_FILE="${3:-}"
ADMIN_USER="${4:-admin}"
ADMIN_PASS="${5:-${MODSTORE_DIGEST_ADMIN_PASSWORD:-}}"
umask 077
WORK_DIR="$(mktemp -d)"
trap 'rm -rf -- "$WORK_DIR"' EXIT
export WORK_DIR


# Secrets and workflow-dispatch input must never be embedded in the SSH command
# line.  The workflow uploads mode-0600 files with constrained names; consume
# and remove them before starting the long-running loop.
if [[ ! -r "$REASON_FILE" || "$REASON_FILE" != /tmp/xcmax-force-loop-*.reason ]]; then
  echo "Invalid or unreadable reason file" >&2
  exit 2
fi
REASON="$(<"$REASON_FILE")"
TOKEN=""
if [ -n "$TOKEN_FILE" ]; then
  if [[ ! -r "$TOKEN_FILE" || "$TOKEN_FILE" != /tmp/xcmax-force-loop-*.token ]]; then
    echo "Invalid or unreadable token file" >&2
    exit 2
  fi
  TOKEN="$(<"$TOKEN_FILE")"
fi
rm -f -- "$REASON_FILE"
[ -z "$TOKEN_FILE" ] || rm -f -- "$TOKEN_FILE"

try_bases=(
  "http://127.0.0.1:9999"
  "http://127.0.0.1:9990"
  "http://127.0.0.1:8788"
  "http://127.0.0.1:8765"
  "http://127.0.0.1:${FHD_PORT}"
  "http://127.0.0.1:5100"
  "http://127.0.0.1:5101"
)

BEARER_TOKEN=""
CHOSEN_BASE=""

# Single probe: health/status logging and base selection both read this result.
choose_base_via_http() {
  local base code ok_flag
  for base in "${try_bases[@]}"; do
    code="$(curl --noproxy '*' -sS --max-time 8 -o "$WORK_DIR/ms-status.json" -w '%{http_code}' \
      "${base}/api/ops/self-maintenance/status?limit=3" || true)"
    ok_flag="$(python3 - <<'PY'
import json
import os
try:
    d = json.load(open(os.path.join(os.environ["WORK_DIR"], "ms-status.json")))
except Exception:
    print("0")
    raise SystemExit(0)
# FHD catch-all may return HTTP 200 + success:false for missing ops routes.
if d.get("ok") is True or d.get("success") is True:
    print("1")
elif isinstance(d.get("cron"), dict) or d.get("memory") is not None:
    print("1")
else:
    print("0")
PY
)"
    echo "status ${base} -> HTTP ${code} ok_flag=${ok_flag}"
    if [[ "${code}" == 2* && "${ok_flag}" == "1" ]]; then
      CHOSEN_BASE="$base"
      return 0
    fi
  done
  return 1
}

ensure_bearer_token() {
  local base="$1"
  local login_code
  [ -n "$ADMIN_PASS" ] || return 1
  printf '%s\0%s' "$ADMIN_USER" "$ADMIN_PASS" | python3 -c 'import json,sys
user, password = sys.stdin.buffer.read().decode().split("\0", 1)
json.dump({"username":user, "password":password}, sys.stdout)' > "$WORK_DIR/login.json"
  login_code="$(curl --noproxy '*' -sS --max-time 15 -o "$WORK_DIR/ms-login.json" -w '%{http_code}' \
    -X POST "${base}/api/auth/login" \
    -H 'Content-Type: application/json' \
    --data-binary @"$WORK_DIR/login.json" || true)"
  echo "login ${base} -> HTTP ${login_code}"
  [[ "${login_code}" == 2* ]] || return 1
  BEARER_TOKEN="$(python3 - <<'PY'
import json
import os
try:
    d = json.load(open(os.path.join(os.environ["WORK_DIR"], "ms-login.json")))
    print(d.get("access_token") or d.get("token") or "")
except Exception:
    print("")
PY
)"
  [ -n "${BEARER_TOKEN}" ]
}

post_run_http() {
  local base="$1"
  printf 'Authorization: Bearer %s\n' "${BEARER_TOKEN:-$TOKEN}" > "$WORK_DIR/authorization"
  local code curl_status=0
  printf '%s' "$REASON" | python3 -c 'import json,sys; json.dump({"reason":sys.stdin.read()}, sys.stdout)' > "$WORK_DIR/reason.json"
  code="$(curl --noproxy '*' -sS --max-time 2400 -o "$WORK_DIR/loop-run.json" -w '%{http_code}' \
    -X POST "${base}/api/ops/self-maintenance/run" \
    -H @"$WORK_DIR/authorization" \
    -H "Content-Type: application/json" \
    --data-binary @"$WORK_DIR/reason.json")" || curl_status=$?
  echo "POST /run HTTP ${code} (curl ${curl_status})"
  # This remote helper runs standalone. Keep its terminal receipt contract in
  # sync with the administrator route and preserve uncertain run IDs for readback.
  python3 - "$WORK_DIR/loop-run.json" "$WORK_DIR/run-id.json" <<'PY' || return 1
import json
import re
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as handle:
        payload = json.load(handle)
except (OSError, ValueError):
    sys.exit(1)
if not isinstance(payload, dict):
    sys.exit(1)
receipt = payload.get("result", payload)
if not isinstance(receipt, dict):
    sys.exit(1)
run_id = receipt.get("run_id")
if not isinstance(run_id, str) or not run_id.strip():
    sys.exit(1)
# Serialize the original ID, including characters shell variables cannot retain.
with open(sys.argv[2], "w", encoding="utf-8") as handle:
    json.dump(run_id, handle)

if any(node.get(flag) is False for node in (payload, receipt) for flag in ("ok", "success")):
    sys.exit(1)
if receipt.get("status") == "completed":
    sys.exit(0)
policy = receipt.get("policy_decision")
if (receipt.get("status") != "completed_merged" or not isinstance(policy, dict)
        or policy.get("action") != "auto_merged_low_risk"):
    sys.exit(1)
merge = policy.get("merge_result")
if not isinstance(merge, dict) or merge.get("ok") is not True or merge.get("merge_requested"):
    sys.exit(1)
commit = merge.get("merge_commit_sha")
confirmed = (isinstance(commit, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", commit)
             and bool(commit.strip("0")))
sys.exit(0 if confirmed else 1)
PY
  [[ "$curl_status" == 0 && "$code" == 2* ]]
}

# Machine-readable outcome for the GitHub job summary.  Emitted on every exit
# path so a skipped/blocked loop can never look like a successful run.
emit_summary() {
  local outcome="$1"
  local detail="$2"
  python3 - "${DEPLOYED_SHA:-}" "${GATE_SUMMARY:-null}" "$outcome" "$detail" "$WORK_DIR/run-id.json" <<'PY'
import json
import sys

deployed, gate, outcome, detail, run_id_path = sys.argv[1:]
try:
    with open(run_id_path, encoding="utf-8") as handle:
        run_id = json.load(handle)
except (OSError, ValueError):
    run_id = ""
try:
    gate_payload = json.loads(gate)
except ValueError:
    gate_payload = {"raw": gate}
print(
    "LOOP_SUMMARY_JSON="
    + json.dumps(
        {
            "deployed_sha": deployed,
            "detail": detail,
            "gate": gate_payload,
            "outcome": outcome,
            "run_id": run_id,
        },
    )
)
PY
}

# Assert the running instance really is the immutable release it claims to be.
# This replaces the old break-glass bypass: the gate now stays fail-closed and
# an operator must deploy the exact SHA instead of faking the manifest.
verify_runtime_identity() {
  local base="$1"
  local deployed_sha health_sha
  deployed_sha="$(python3 - <<'PY'
import json
import os

try:
    print(json.load(open(os.environ["MODSTORE_RELEASE_MANIFEST"])).get("git_sha") or "")
except Exception:
    print("")
PY
)"
  health_sha="$(curl --noproxy '*' -fsS --max-time 10 "${base}/api/health" 2>/dev/null \
    | python3 -c 'import json,sys
try:
    print(json.load(sys.stdin).get("git_sha") or "")
except Exception:
    print("")')"
  echo "runtime identity deployed=${deployed_sha:-missing} health=${health_sha:-missing}" >&2
  [[ "$deployed_sha" =~ ^[0-9a-f]{40}$ ]] \
    || { echo "set MODSTORE_RELEASE_MANIFEST to the installed immutable manifest with an exact git_sha" >&2; return 1; }
  [[ "$health_sha" == "$deployed_sha" ]] \
    || { echo "running health identity differs from the immutable release manifest" >&2; return 1; }
  if [ -n "${TARGET_SHA:-}" ]; then
    [[ "$TARGET_SHA" == "$deployed_sha" ]] || {
      echo "deployed ${deployed_sha} != requested ${TARGET_SHA}; deploy that exact SHA via modstore-prod-deploy.yml first" >&2
      return 1
    }
  fi
  printf '%s' "$deployed_sha"
}

# The gate itself must agree that provenance is clean before any mutation.
verify_provenance_gate() {
  local status_file="$1"
  python3 - "$status_file" <<'PY'
import json
import sys

payload = json.load(open(sys.argv[1], encoding="utf-8"))
gate = payload.get("current_gate") or {}
gaps = [str(item) for item in (gate.get("gaps") or [])]
blocked = [item for item in gaps if "runtime provenance blocked" in item]
if blocked:
    print("runtime provenance blocked: " + "; ".join(blocked), file=sys.stderr)
    raise SystemExit(1)
provenance = gate.get("runtime_provenance")
if isinstance(provenance, dict) and provenance.get("ok") is False:
    print("runtime provenance ok=false", file=sys.stderr)
    raise SystemExit(1)
print(
    json.dumps(
        {
            "gaps": gaps,
            "provenance": provenance if isinstance(provenance, dict) else None,
            "signal_count": gate.get("signal_count"),
        },
        ensure_ascii=False,
    )
)
PY
}

# Fail-closed preflight: prove the running instance is an exact immutable
# release AND that the gate itself reports clean provenance.  Nothing below
# mutates code until both checks pass.  The base probe is the same one the
# single maintenance command uses.
CHOSEN_BASE=""
PREFLIGHT_BASE=""
if choose_base_via_http; then
  PREFLIGHT_BASE="$CHOSEN_BASE"
fi
if [ -z "${PREFLIGHT_BASE}" ]; then
  emit_summary "identity_unavailable" "no MODstore status listener answered"
  echo "No MODstore status listener answered; cannot verify runtime identity" >&2
  exit 3
fi
echo "Preflight status base=${PREFLIGHT_BASE}"
if ! DEPLOYED_SHA="$(verify_runtime_identity "$PREFLIGHT_BASE")"; then
  emit_summary "identity_failed" "runtime identity preflight failed"
  exit 6
fi
if ! GATE_SUMMARY="$(verify_provenance_gate "$WORK_DIR/ms-status.json")"; then
  emit_summary "provenance_blocked" "runtime provenance gate blocked"
  exit 7
fi
echo "Preflight gate=${GATE_SUMMARY}"

# The verified HTTP service owns the transaction, even if its response is lost.
if [ -z "$TOKEN" ] && ! ensure_bearer_token "$PREFLIGHT_BASE"; then
  emit_summary "authentication_failed" "maintenance session unavailable"
  exit 3
fi
if post_run_http "$PREFLIGHT_BASE"; then
  emit_summary "completed" "http:${PREFLIGHT_BASE}"
  exit 0
fi

# A service restart can interrupt a request after an accepted run. Status is
# diagnostic only: another operator's latest run cannot confirm our command.
curl --noproxy '*' -fsS --max-time 8 -o "${WORK_DIR}/readback.json" \
  "${PREFLIGHT_BASE}/api/ops/self-maintenance/status?limit=3" || true
emit_summary "unconfirmed" "check original run on ${PREFLIGHT_BASE}"
exit 3
