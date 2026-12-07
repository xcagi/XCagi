#!/usr/bin/env python3
"""Generate manifest.json and download-release.json for XCAGI releases.

Outputs an enterprise-only stable manifest with two channels:
  - auto_update:       {base}/{sku}/{filename}      (electron-updater)
  - official_download: {base}/{sku}/{filename}      (官网下载页)

Manifest schema (verified by scripts/deploy/verify-download.sh):
{
  "version": "1.0.0.0",
  "git_sha": "...",
  "generated_at": "ISO-8601",
  "channels": {
    "auto_update": {
      "base_url": "https://xiu-ci.com/releases/stable",
      "enterprise": { ... }
    },
    "official_download": {
      "base_url": "https://xiu-ci.com/xcagi-v1.0.0.0",
      ...
    }
  }
}

macOS uses an array because a single SKU may ship multiple arches (arm64 + x64).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.release.public_release_notes import public_history  # noqa: E402

# Product-line SSOT: specs/product-lines-3-plus-2.md.
# The frozen personal SKU is historical and must stay out of current channels.
ACTIVE_RELEASE_SKUS = ("enterprise",)
FROZEN_RELEASE_SKUS = ("personal",)
_GIT_SHA = re.compile(r"^[0-9a-f]{40}$")


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def detect_platform(filename: str) -> str | None:
    name = filename.lower()
    if name.endswith(".exe"):
        return "win"
    if name.endswith(".dmg"):
        return "mac"
    if name.endswith(".pkg"):
        return "mac"
    if name.endswith(".apk"):
        return "android"
    if name.endswith(".ipa"):
        return "ios"
    if name.endswith(".hap"):
        return "harmony"
    return None


# electron-updater only consumes the desktop feeds; mobile packages are exposed
# through the official download channel so the auto-update URLs stay valid.
AUTO_UPDATE_PLATFORMS = ("win", "mac", "android")
OFFICIAL_DOWNLOAD_PLATFORMS = ("win", "mac", "android", "ios", "harmony")


def build_entry(base_url: str, sku: str, file_path: Path) -> dict:
    return {
        "url": f"{base_url.rstrip('/')}/{sku}/{file_path.name}",
        "sha256": compute_sha256(file_path),
        "size": file_path.stat().st_size,
        "filename": file_path.name,
    }


def collect_sku_files(release_root: Path, sku: str) -> list[Path]:
    sku_dir = release_root / sku
    if not sku_dir.is_dir():
        return []
    files: list[Path] = []
    for path in sorted(sku_dir.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        if name.endswith(".blockmap"):
            continue
        if name.startswith("latest") and name.endswith((".yml", ".yaml")):
            continue
        if name in {"manifest.json", "download-release.json"}:
            continue
        if detect_platform(name) is None:
            continue
        files.append(path)
    return files


def build_channel(base_url: str, release_root: Path, platforms: tuple[str, ...]) -> dict:
    channel: dict = {"base_url": base_url}
    for sku in ACTIVE_RELEASE_SKUS:
        sku_files = collect_sku_files(release_root, sku)
        if not sku_files:
            continue
        sku_section: dict = {}
        for path in sku_files:
            platform = detect_platform(path.name)
            if platform is None or platform not in platforms:
                continue
            entry = build_entry(base_url, sku, path)
            if platform == "mac":
                sku_section.setdefault("mac", []).append(entry)
            else:
                sku_section[platform] = entry
        if sku_section:
            channel[sku] = sku_section
    return channel


def win_installer_mb(release_root: Path) -> int:
    for sku in ACTIVE_RELEASE_SKUS:
        for path in collect_sku_files(release_root, sku):
            if path.name.endswith(".exe"):
                return int(round(path.stat().st_size / (1024 * 1024)))
    return 0


def update_metadata_signatures(release_root: Path) -> dict[str, str]:
    signatures: dict[str, str] = {}
    for platform, name in (("win", "latest.yml"), ("mac", "latest-mac.yml")):
        for sku in ACTIVE_RELEASE_SKUS:
            path = release_root / sku / name
            if not path.is_file():
                continue
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith("signature:"):
                    signatures[platform] = line.partition(":")[2].strip()
                    break
    return signatures


def load_release_history(source: Path, version: str) -> list[dict]:
    """Load the website changelog from the release SSOT and fail closed on drift."""
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read release metadata source {source}: {exc}") from exc

    for key in ("version_lock", "download_version"):
        if str(payload.get(key) or "") != version:
            raise ValueError(
                f"release metadata {key} does not match requested version: "
                f"{payload.get(key)!r} != {version!r}"
            )

    history = payload.get("release_history")
    if not isinstance(history, list) or not history:
        raise ValueError("release metadata must contain a non-empty release_history")
    latest = history[0]
    if not isinstance(latest, dict) or str(latest.get("version") or "") != version:
        raise ValueError("release_history[0].version must match the requested version")
    for key in ("date", "title", "channel"):
        if not isinstance(latest.get(key), str) or not latest[key].strip():
            raise ValueError(f"release_history[0].{key} must be a non-empty string")
    notes = latest.get("notes")
    if (
        not isinstance(notes, list)
        or not notes
        or not all(isinstance(note, str) and note.strip() for note in notes)
    ):
        raise ValueError("release_history[0].notes must contain non-empty strings")
    return public_history(history)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument(
        "--release-dir", required=True, help="Root containing <release-subdir>/<sku>/"
    )
    parser.add_argument(
        "--release-subdir", required=True, help="Subdirectory name like xcagi-v1.0.0.0"
    )
    parser.add_argument("--git-sha", required=True)
    parser.add_argument("--official-download-only", action="store_true",
                        help="Publish website links without issuing OTA installer identities.")
    parser.add_argument("--generated-at", help="Timestamp of the original completed build.")
    parser.add_argument("--build-workflow-run-id", default="")
    parser.add_argument("--frontend-workflow-run-id", default="")
    parser.add_argument(
        "--release-id",
        default="",
        help="Immutable identity; defaults to xcagi-<version>-<40-char git sha>.",
    )
    parser.add_argument(
        "--android-version",
        default="",
        help="Published enterprise Android product version to preserve in the website pointer.",
    )
    parser.add_argument(
        "--android-git-sha",
        default="",
        help="Git SHA of the separately guarded enterprise Android artifact.",
    )
    parser.add_argument("--output", required=True, help="manifest.json output path")
    parser.add_argument(
        "--download-release-output",
        required=True,
        help="download-release.json output path",
    )
    parser.add_argument(
        "--release-metadata-source",
        default="",
        help=(
            "Release SSOT containing version_lock, download_version, and release_history. "
            "When provided, version drift or a missing current changelog entry fails closed."
        ),
    )
    parser.add_argument(
        "--linked-issues",
        default="",
        help=(
            "Comma-separated GitHub issue numbers closed by this release "
            "(see scripts/dev/extract_release_linked_issues.py). Written into the "
            "manifest so acceptance receipts can be traced back to work orders."
        ),
    )
    parser.add_argument(
        "--auto-update-base",
        default="https://xiu-ci.com/releases/stable",
    )
    parser.add_argument(
        "--official-download-base",
        default=None,
        help="Defaults to https://xiu-ci.com/xcagi-v{version}",
    )
    args = parser.parse_args()

    git_sha = str(args.git_sha or "").strip().lower()
    if not _GIT_SHA.fullmatch(git_sha):
        print("[error] --git-sha must be a full lowercase 40-character SHA", file=sys.stderr)
        return 1
    release_id = str(args.release_id or f"xcagi-{args.version}-{git_sha}").strip()
    expected_release_id = f"xcagi-{args.version}-{git_sha}"
    if release_id != expected_release_id:
        print(
            f"[error] release identity mismatch: {release_id!r} != {expected_release_id!r}",
            file=sys.stderr,
        )
        return 1

    official_base = args.official_download_base or f"https://xiu-ci.com/xcagi-v{args.version}"
    linked_issues = sorted(
        {
            int(n)
            for n in re.split(r"[,\s]+", str(args.linked_issues or "").strip())
            if n.isdigit() and int(n) > 0
        }
    )
    release_root = Path(args.release_dir) / args.release_subdir
    if not release_root.is_dir():
        print(f"[error] release root not found: {release_root}", file=sys.stderr)
        return 1

    official_download = build_channel(
        official_base, release_root, OFFICIAL_DOWNLOAD_PLATFORMS
    )
    release_ready = all(
        official_download.get(sku, {}).get("win") and official_download.get(sku, {}).get("mac")
        for sku in ACTIVE_RELEASE_SKUS
    )

    manifest = {
        "schema": "xcagi.download_manifest/v1",
        "version": args.version,
        "release_ready": release_ready,
        "active_skus": list(ACTIVE_RELEASE_SKUS),
        "frozen_skus": list(FROZEN_RELEASE_SKUS),
        "primary_sku": "enterprise",
        "git_sha": git_sha,
        "release_id": release_id,
        "build_workflow_run_id": str(args.build_workflow_run_id or ""),
        "frontend_workflow_run_id": str(args.frontend_workflow_run_id or ""),
        "update_metadata_signatures": update_metadata_signatures(release_root),
        "generated_at": args.generated_at or datetime.datetime.now(datetime.UTC).isoformat(),
        "channels": {
            "official_download": official_download,
        },
    }

    if not args.official_download_only:
        manifest["channels"]["auto_update"] = build_channel(
            args.auto_update_base, release_root, AUTO_UPDATE_PLATFORMS
        )
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"[ok] wrote {output_path} ({output_path.stat().st_size} bytes)")

    download_release = {
        "schema": "xcagi.download_release.public/v1",
        "version_lock": args.version,
        "download_version": args.version,
        "release_ready": release_ready,
        "active_skus": list(ACTIVE_RELEASE_SKUS),
        "frozen_skus": list(FROZEN_RELEASE_SKUS),
        "primary_sku": "enterprise",
        "git_sha": git_sha,
        "release_id": release_id,
        "build_workflow_run_id": manifest["build_workflow_run_id"],
        "frontend_workflow_run_id": manifest["frontend_workflow_run_id"],
        "generated_at": manifest["generated_at"],
        "win_installer_mb": win_installer_mb(release_root),
        "cos_base_url": official_base,
        "release_root": official_base,
        "manifest_url": f"{official_base}/manifest.json",
        "linked_issues": linked_issues,
    }
    if not args.official_download_only:
        download_release["auto_update_base"] = args.auto_update_base
    if args.android_version:
        download_release["android_version"] = args.android_version
    if args.android_git_sha:
        download_release["android_git_sha"] = args.android_git_sha
    if args.release_metadata_source:
        try:
            download_release["release_history"] = load_release_history(
                Path(args.release_metadata_source), args.version
            )
        except ValueError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 1

    dr_output = Path(args.download_release_output)
    dr_output.parent.mkdir(parents=True, exist_ok=True)
    dr_output.write_text(
        json.dumps(download_release, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"[ok] wrote {dr_output} ({dr_output.stat().st_size} bytes)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
