#!/usr/bin/env bash
# shellcheck shell=bash

verify_release_identity_payload() {
  local payload="$1"
  local expected_git_sha="$2"
  local expected_image_digest="${3:-}"
  local expected_artifact_sha256="${4:-}"
  local expected_admin_console_sha256="${5:-}"

  local verification_mode="${6:-identity}"

  if [[ -z "$expected_git_sha" ]]; then
    echo "[identity] expected git SHA is required" >&2
    return 1
  fi
  HEALTH_PAYLOAD="$payload" EXPECTED_GIT_SHA="$expected_git_sha" \
    EXPECTED_IMAGE_DIGEST="$expected_image_digest" \
    EXPECTED_ARTIFACT_SHA256="$expected_artifact_sha256" \
    EXPECTED_ADMIN_CONSOLE_SHA256="$expected_admin_console_sha256" \
    VERIFICATION_MODE="$verification_mode" python3 - <<'PY'
import json
import os
import sys

def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("ambiguous health identity")
        result[key] = value
    return result


def reject_constant(_value):
    raise ValueError("invalid JSON constant")


try:
    payload = json.loads(os.environ["HEALTH_PAYLOAD"], object_pairs_hook=unique_object,
                         parse_constant=reject_constant)
except (KeyError, ValueError, RecursionError):
    print("[identity] invalid health JSON", file=sys.stderr)
    raise SystemExit(1)

if not isinstance(payload, dict):
    print("[identity] health JSON must be an object", file=sys.stderr)
    raise SystemExit(1)
mode = os.environ["VERIFICATION_MODE"]
if mode == "health":
    runtime = payload.get("runtime")
    if (
        payload.get("status") not in ("healthy", "degraded")
        or not isinstance(runtime, dict)
        or runtime.get("status") not in ("healthy", "degraded")
        or runtime.get("blockers") != []
    ):
        print("[identity] required runtime readiness not verified", file=sys.stderr)
        raise SystemExit(1)
elif mode != "identity":
    print("[identity] unknown verification mode", file=sys.stderr)
    raise SystemExit(1)

build = payload.get("build", payload)
if not isinstance(build, dict):
    print("[identity] malformed build identity", file=sys.stderr)
    raise SystemExit(1)
actual_sha = str(build.get("git_sha") or "")
actual_digest = str(build.get("image_digest") or "")
actual_artifact = str(build.get("artifact_sha256") or "")
actual_admin = str(build.get("admin_console_sha256") or "")
expected_sha = os.environ["EXPECTED_GIT_SHA"]
expected_digest = os.environ.get("EXPECTED_IMAGE_DIGEST", "")
expected_artifact = os.environ.get("EXPECTED_ARTIFACT_SHA256", "")
expected_admin = os.environ.get("EXPECTED_ADMIN_CONSOLE_SHA256", "")
# Legacy probes omitted this field. Once advertised, the installed UI
# source must agree even if the configured asset checksum still matches.
if expected_admin and "admin_console_git_sha" in build and build["admin_console_git_sha"] != expected_sha:
    print("[identity] admin console git SHA mismatch", file=sys.stderr)
    raise SystemExit(1)
if actual_sha != expected_sha:
    print(
        f"[identity] git SHA mismatch expected={expected_sha} actual={actual_sha or '<missing>'}",
        file=sys.stderr,
    )
    raise SystemExit(1)
if expected_digest and actual_digest != expected_digest:
    print(
        f"[identity] image digest mismatch expected={expected_digest} actual={actual_digest or '<missing>'}",
        file=sys.stderr,
    )
    raise SystemExit(1)
if expected_artifact and actual_artifact != expected_artifact:
    print(
        f"[identity] artifact SHA256 mismatch expected={expected_artifact} actual={actual_artifact or '<missing>'}",
        file=sys.stderr,
    )
    raise SystemExit(1)
if expected_admin and actual_admin != expected_admin:
    print(
        f"[identity] admin console SHA256 mismatch expected={expected_admin} actual={actual_admin or '<missing>'}",
        file=sys.stderr,
    )
    raise SystemExit(1)
print(json.dumps({"admin_console_sha256": actual_admin, "artifact_sha256": actual_artifact, "git_sha": actual_sha, "image_digest": actual_digest}, sort_keys=True))
PY
}

verify_release_health_identity() {
  local health_url="$1"
  local expected_git_sha="$2"
  local expected_image_digest="${3:-}"
  local expected_artifact_sha256="${4:-}"
  local expected_admin_console_sha256="${5:-}"
  local payload

  payload="$(curl --noproxy '*' -fsS --max-time 8 "$health_url")" || return 1
  verify_release_identity_payload \
    "$payload" "$expected_git_sha" "$expected_image_digest" "$expected_artifact_sha256" "$expected_admin_console_sha256" health
}

# Compare the served UI against its independently recorded release tree.
verify_release_admin_files() {
  local root="$1" git_sha="$2" admin_sha="$3"
  python3 "${BASH_SOURCE[0]%/*}/verify_admin_console.py" \
    --root "$root" --base-url "http://127.0.0.1:${HEALTH_PORT}/admin/" \
    --expected-git-sha "$git_sha" --expected-sha256 "$admin_sha"
}

# The recovered service must report the previous complete identity, including
# runtime readiness. A first deployment may have no prior verifiable identity.
verify_restored_release_health() {
  local url="$1" git_sha="$2" image="$3" artifact="$4" admin="$5"
  local attempt retries="${FHD_HEALTH_RETRIES:-30}" interval="${FHD_HEALTH_INTERVAL:-2}"
  if [[ ! "$git_sha" =~ ^[0-9a-f]{40}$ || ! "$artifact" =~ ^[0-9a-f]{64}$ || ! "$admin" =~ ^[0-9a-f]{64}$ ]]; then
    echo "[identity] previous release identity is incomplete; recovery unconfirmed" >&2
    return 1
  fi
  [[ "$retries" =~ ^[1-9][0-9]*$ ]] || { echo "[identity] invalid recovery retry count" >&2; return 1; }
  for ((attempt=1; attempt<=retries; attempt++)); do
    if verify_release_health_identity "$url" "$git_sha" "$image" "$artifact" "$admin"; then
      return 0
    fi
    if (( attempt < retries )); then sleep "$interval"; fi
  done
  echo "[identity] restored service did not confirm its previous release and runtime readiness" >&2
  return 1
}
