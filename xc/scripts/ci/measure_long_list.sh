#!/usr/bin/env bash
# Run one revision's original Vue fixture and record its actual browser identity.
set -euo pipefail
checkout=$(realpath "$1")
side=$2
expected=$3
output=$(realpath -m "$4")
case "$side" in
  baseline) strict=0 ;;
  candidate) strict=1 ;;
  *) exit 2 ;;
esac
actual=$(git -C "$checkout" rev-parse --verify HEAD)
[[ "$expected" =~ ^[0-9a-f]{40}$ && "$actual" == "$expected" ]]
git -C "$checkout" diff --quiet HEAD -- xc/frontend
mkdir -p "$output/$side"
cd "$checkout/xc/frontend"
export SOURCE_SHA="$actual" UI_PERF_OUTPUT_DIR="$output/$side/long-list" LIST_PERF_ASSERT_BOUNDED="$strict"
node --input-type=module - "$output/$side/environment.json" <<'JS'
import fs from 'node:fs'
import { createHash } from 'node:crypto'
import { chromium } from '@playwright/test'
const browser = await chromium.launch()
try {
  fs.writeFileSync(process.argv[2], JSON.stringify({
    source_sha: process.env.SOURCE_SHA, node: process.version, chromium: browser.version(),
    lock_sha256: createHash('sha256').update(fs.readFileSync('package-lock.json')).digest('hex'),
    run_id: process.env.GITHUB_RUN_ID ?? null, attempt: process.env.GITHUB_RUN_ATTEMPT ?? null,
    platform: process.platform, architecture: process.arch,
  }, null, 2) + '\n')
} finally {
  await browser.close()
}
JS
node node_modules/playwright/cli.js test --config playwright.long-list-perf.config.ts 2>&1 | tee "$output/$side/playwright.log"
