#!/usr/bin/env bash
# Move root-level _archive out of the checked-out workspace.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
if [[ ! -d "${ROOT}/_archive" ]]; then
  echo "OK: no root _archive/ in workspace"
  exit 0
fi

ARCHIVE_ROOT="${XCAGI_ARCHIVE_ROOT:-${XCMAX_ARCHIVE_ROOT:-}}"
: "${ARCHIVE_ROOT:?Set XCAGI_ARCHIVE_ROOT to an archive directory outside the checkout}"
TARGET="$(python3 - "$ROOT" "$ARCHIVE_ROOT" <<'PY_LOCATION'
from pathlib import Path
import sys

repo, destination = (Path(arg).expanduser().resolve() for arg in sys.argv[1:])
target = (destination / "xcmax-archive-202606").resolve()
if target == repo or repo in target.parents:
    raise SystemExit("Archive destination must be outside the checkout")
print(target)
PY_LOCATION
)"

mkdir -p "${TARGET}"
rsync -a "${ROOT}/_archive/" "${TARGET}/"
rm -rf "${ROOT}/_archive"
echo "Moved root _archive/ to ${TARGET}/"
