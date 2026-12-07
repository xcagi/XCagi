#!/usr/bin/env bash
# Produce the deployable image from the same checkout and shared web build.
set -euo pipefail

cd "$(dirname "$0")/../.."
source scripts/deploy/lib/version.sh
sha="$(git rev-parse HEAD)"
version="$(product_version)"
if [[ "$sha" != "${GITHUB_SHA:?missing source commit}" || "$version" != "${PRODUCT_VERSION:?missing candidate version}" ]]; then
  echo "Server candidate source or version does not match the checkout" >&2
  exit 1
fi
: "${RUNNER_TEMP:?missing output directory}" "${GITHUB_RUN_ID:?missing build run}" "${GITHUB_RUN_ATTEMPT:?missing build attempt}"
index="templates/vue-dist/index.html"
test -s "$index" || { echo "Shared frontend index missing" >&2; exit 1; }

admin_dir="templates/admin-vue-dist"
if ! [[ "${ADMIN_ARCHIVE_ID:-}" =~ ^[1-9][0-9]*$ && "${ADMIN_ARCHIVE_SHA256:-}" =~ ^[0-9a-f]{64}$ ]]; then
  echo "Missing same-run admin archive identity" >&2
  exit 1
fi
admin_tree_sha="$(python3 scripts/deploy/lib/verify_admin_console.py --root "$admin_dir" --expected-git-sha "$sha" | jq -er .sha256)"
admin_index_sha="$(sha256sum "$admin_dir/index.html" | cut -d ' ' -f1)"

tag="xcagi-server-candidate:$sha"
docker buildx build --platform linux/amd64 --target production --load \
  --label "org.opencontainers.image.revision=$sha" \
  --label "org.opencontainers.image.version=$version" \
  --tag "$tag" --file Dockerfile .
image_id="$(docker image inspect --format '{{.Id}}' "$tag")"
archive="xcagi-server-${version}-linux-amd64.tar.gz"
packages="$RUNNER_TEMP/xcagi-server-package"
receipts="$RUNNER_TEMP/xcagi-server-receipt"
mkdir -p "$packages" "$receipts"
docker image save "$tag" | gzip -1 > "$packages/$archive"
# Reload the exported bytes into the disposable runner before accepting their digest.
docker image rm "$tag"
docker image load --input "$packages/$archive"
test "$(docker image inspect --format '{{.Id}}' "$tag")" = "$image_id"
test "$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$tag")" = "linux/amd64"
test "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$tag")" = "$sha"
test "$(docker image inspect --format '{{index .Config.Labels "version"}}' "$tag")" = "$version"
test "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.version"}}' "$tag")" = "$version"

index_sha="$(sha256sum "$index" | cut -d ' ' -f1)"
test "$(docker run --rm --network none --entrypoint sha256sum "$tag" "/app/$index" | cut -d ' ' -f1)" = "$index_sha"
docker run --rm --network none --entrypoint python "$tag" -m scripts.deploy.lib.verify_admin_console \
  --root "$admin_dir" --expected-git-sha "$sha" --expected-sha256 "$admin_tree_sha" --verify-mounted
docker run --rm --network none --entrypoint gunicorn "$tag" --check-config --config gunicorn_config.py run:app
docker run --rm --network none --entrypoint python "$tag" scripts/dev/provision_memory_model.py --verify-only
(cd "$packages" && sha256sum "$archive") > "$receipts/SHA256SUMS"
jq -n --arg source_sha "$sha" --arg version "$version" --arg image_id "$image_id" \
  --arg filename "$archive" --arg frontend_index_sha256 "$index_sha" \
  --arg admin_id "$ADMIN_ARCHIVE_ID" --arg admin_zip "$ADMIN_ARCHIVE_SHA256" \
  --arg admin_tree "$admin_tree_sha" --arg admin_index "$admin_index_sha" \
  --arg run_id "$GITHUB_RUN_ID" --arg run_attempt "$GITHUB_RUN_ATTEMPT" \
  --argjson size "$(stat -c %s "$packages/$archive")" \
  '{source_sha:$source_sha,version:$version,platform:"linux/amd64",image_id:$image_id,
    filename:$filename,size:$size,frontend_index_sha256:$frontend_index_sha256,
    admin_console:{artifact_id:$admin_id,archive_sha256:$admin_zip,tree_sha256:$admin_tree,index_sha256:$admin_index},
    run_id:$run_id,run_attempt:$run_attempt}' > "$receipts/build-info.json"
