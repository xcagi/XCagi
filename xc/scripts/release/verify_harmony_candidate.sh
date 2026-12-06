#!/usr/bin/env bash
# Verify the frozen package before exposing its checksum. The extracted signing
# material stays on the runner and is never part of the public receipt.
set -euo pipefail
tool=$1
hap=$2
rm -f -- "$hap.sha256"
test -s "$hap"
work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/xcagi-hap-verify.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
java -jar "$tool" verify-app -inFile "$hap" \
  -outCertChain "$work/certificates.cer" -outProfile "$work/profile.p7b"
test -s "$work/certificates.cer"
test -s "$work/profile.p7b"
(cd "$(dirname -- "$hap")" && sha256sum -- "$(basename -- "$hap")") > "$work/checksum"
mv -- "$work/checksum" "$hap.sha256"
