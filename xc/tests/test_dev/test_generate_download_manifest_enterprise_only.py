from __future__ import annotations

import hashlib
import http.server
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

FHD_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = FHD_ROOT / "scripts" / "package" / "generate-download-manifest.py"
VERIFY_SCRIPT = FHD_ROOT / "scripts" / "deploy" / "verify-download.sh"
RELEASE_WORKFLOW = FHD_ROOT / ".github" / "workflows" / "release-desktop.yml"
ROOT_WORKFLOWS = FHD_ROOT.parent / ".github/workflows"
FINALIZE_MACOS_DMG = FHD_ROOT / "scripts" / "package" / "finalize-macos-dmg.sh"
VERIFY_MACOS_DMG = FHD_ROOT / "scripts" / "package" / "verify-macos-release-dmg.sh"
BUILD_INFO_SCRIPT = FHD_ROOT / "scripts" / "package" / "generate-desktop-build-info.py"


def _generate(tmp_path: Path, *, include_enterprise_mac: bool = True) -> tuple[dict, dict]:
    git_sha = "a" * 40
    release_root = tmp_path / "release" / "xcagi-v1.0.0.0"
    enterprise = release_root / "enterprise"
    personal = release_root / "personal"
    enterprise.mkdir(parents=True)
    personal.mkdir(parents=True)

    (enterprise / "XCAGI-Enterprise-Setup-1.0.0.0-x64.exe").write_bytes(b"MZenterprise")
    if include_enterprise_mac:
        (enterprise / "XCAGI-Enterprise-1.0.0.0-mac-arm64.dmg").write_bytes(b"enterprise-dmg")

    # A stale/future-compatible personal directory must never leak into stable output.
    (personal / "XCAGI-Personal-Setup-1.0.0.0-x64.exe").write_bytes(b"MZpersonal")
    (personal / "XCAGI-Personal-1.0.0.0-mac-arm64.dmg").write_bytes(b"personal-dmg")

    manifest_path = tmp_path / "manifest.json"
    release_path = tmp_path / "download-release.json"
    metadata_path = tmp_path / "download-release-source.json"
    metadata_path.write_text(
        json.dumps(
            {
                "version_lock": "1.0.0.0",
                "download_version": "1.0.0.0",
                "release_history": [
                    {
                        "version": "1.0.0.0",
                        "date": "2026-07-13",
                        "title": "企业版稳定发布基线",
                        "channel": "稳定版",
                        "notes": ["公开发布 Windows 与 macOS 企业版。"],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--version",
            "1.0.0.0",
            "--release-dir",
            str(tmp_path / "release"),
            "--release-subdir",
            "xcagi-v1.0.0.0",
            "--git-sha",
            git_sha,
            "--android-version",
            "1.0.0.0",
            "--android-git-sha",
            "a" * 40,
            "--release-metadata-source",
            str(metadata_path),
            "--output",
            str(manifest_path),
            "--download-release-output",
            str(release_path),
        ],
        check=True,
    )
    return json.loads(manifest_path.read_text()), json.loads(release_path.read_text())


def test_stable_manifest_is_enterprise_only_even_when_personal_files_exist(tmp_path: Path) -> None:
    manifest, public_release = _generate(tmp_path)

    assert manifest["release_ready"] is True
    assert manifest["active_skus"] == ["enterprise"]
    assert manifest["frozen_skus"] == ["personal"]
    assert manifest["primary_sku"] == "enterprise"
    assert manifest["git_sha"] == "a" * 40
    assert manifest["release_id"] == f"xcagi-1.0.0.0-{'a' * 40}"
    for channel in manifest["channels"].values():
        assert "enterprise" in channel
        assert "personal" not in channel

    assert public_release["release_ready"] is True
    assert public_release["active_skus"] == ["enterprise"]
    assert public_release["frozen_skus"] == ["personal"]
    assert public_release["primary_sku"] == "enterprise"
    assert public_release["release_id"] == manifest["release_id"]
    assert public_release["win_installer_mb"] == 0
    assert public_release["android_version"] == "1.0.0.0"
    assert public_release["android_git_sha"] == "a" * 40
    assert public_release["release_history"][0]["version"] == "1.0.0.0"


def test_release_metadata_version_drift_fails_closed(tmp_path: Path) -> None:
    release_root = tmp_path / "release" / "xcagi-v1.0.0.1" / "enterprise"
    release_root.mkdir(parents=True)
    (release_root / "XCAGI-Enterprise-Setup-1.0.0.1-x64.exe").write_bytes(b"MZ")
    (release_root / "XCAGI-Enterprise-1.0.0.1-mac-arm64.dmg").write_bytes(b"dmg")
    metadata_path = tmp_path / "download-release-source.json"
    metadata_path.write_text(
        json.dumps(
            {
                "version_lock": "1.0.0.0",
                "download_version": "1.0.0.0",
                "release_history": [],
            }
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--version",
            "1.0.0.1",
            "--release-dir",
            str(tmp_path / "release"),
            "--release-subdir",
            "xcagi-v1.0.0.1",
            "--git-sha",
            "b" * 40,
            "--release-metadata-source",
            str(metadata_path),
            "--output",
            str(tmp_path / "manifest.json"),
            "--download-release-output",
            str(tmp_path / "download-release.json"),
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode != 0
    assert "version_lock does not match requested version" in result.stderr


def test_release_identity_must_match_version_and_full_sha(tmp_path: Path) -> None:
    release_root = tmp_path / "release" / "xcagi-v1.0.0.1" / "enterprise"
    release_root.mkdir(parents=True)
    (release_root / "XCAGI-Enterprise-Setup-1.0.0.1-x64.exe").write_bytes(b"MZ")

    common = [
        sys.executable,
        str(SCRIPT),
        "--version",
        "1.0.0.1",
        "--release-dir",
        str(tmp_path / "release"),
        "--release-subdir",
        "xcagi-v1.0.0.1",
        "--output",
        str(tmp_path / "manifest.json"),
        "--download-release-output",
        str(tmp_path / "download-release.json"),
    ]
    invalid_sha = subprocess.run([*common, "--git-sha", "abc123"], capture_output=True, text=True)
    assert invalid_sha.returncode == 1
    assert "40-character SHA" in invalid_sha.stderr

    git_sha = "b" * 40
    mismatched_id = subprocess.run(
        [
            *common,
            "--git-sha",
            git_sha,
            "--release-id",
            f"xcagi-1.0.0.1-{'c' * 40}",
        ],
        capture_output=True,
        text=True,
    )
    assert mismatched_id.returncode == 1
    assert "release identity mismatch" in mismatched_id.stderr


def test_frozen_personal_has_no_secondary_stable_desktop_publisher() -> None:
    """Only the enterprise FHD workflow may write desktop stable artifacts."""

    assert not (ROOT_WORKFLOWS / "modstore-build-desktop.yml").exists()
    for path in ROOT_WORKFLOWS.glob("*.y*ml"):
        assert "modstore-build-desktop.yml" not in path.read_text(encoding="utf-8")


def test_store_distribution_has_no_secondary_stable_desktop_publisher() -> None:
    from tests.public_site_contract import market_contract_root

    assert not (market_contract_root() / ".github/workflows/build-desktop.yml").exists()


def test_release_is_not_ready_without_enterprise_windows_and_macos(tmp_path: Path) -> None:
    manifest, public_release = _generate(tmp_path, include_enterprise_mac=False)

    assert manifest["release_ready"] is False
    assert public_release["release_ready"] is False


def test_release_workflow_uses_fhd_relative_download_verifier_path() -> None:
    workflow = RELEASE_WORKFLOW.read_text()

    assert (
        'bash scripts/deploy/verify-download.sh "${RUNNER_TEMP}/manifest/manifest.json"' in workflow
    )
    assert "bash xc/scripts/deploy/verify-download.sh" not in workflow
    assert "verify_only:" in workflow
    assert "inputs.verify_only == true || needs.generate-manifest.result == 'success'" in workflow
    assert '"https://xiu-ci.com/xcagi-v${version}/manifest.json"' in workflow
    assert "Sign reconstructed update metadata" in workflow
    assert 'python scripts/dev/sign_update_metadata.py "$metadata"' in workflow
    assert "Verify public update metadata parity and signed identity" in workflow
    assert 'cmp -s "$stable" "$official"' in workflow
    assert "^signature: ed25519:" in workflow
    assert 'grep -Fxq "buildSha: ${expected_sha}"' in workflow
    assert "Publish verified website download pointer" in workflow
    assert '.active_skus == ["enterprise"]' in workflow
    assert "public_site_pointer_targets.py" in workflow
    assert "if: ${{ inputs.verify_only != true }}" in workflow
    assert "--release-metadata-source config/download_release.json" in workflow
    assert "and .release_history[0].version == $manifest[0].version" in workflow
    assert "verify-download-center:" in workflow
    assert "https://xiu-ci.com/download/releases?release-run=${GITHUB_RUN_ID}" in workflow
    assert "needs.verify-download-center.result == 'success'" in workflow

    publish = workflow.split("  publish-website-pointer:", 1)[1].split("  verify-download-center:", 1)[0]
    assert 'scp "${SSH_OPTS[@]}" "$pointer" "root@${HOST}:${remote_tmp}"' in publish
    assert 'mv -f \'$remote_tmp\' \'$target\'' in publish


def test_release_workflow_notarizes_outer_dmg_and_hard_fails_gatekeeper() -> None:
    workflow = RELEASE_WORKFLOW.read_text()
    finalize_script = FINALIZE_MACOS_DMG.read_text()
    verify_script = VERIFY_MACOS_DMG.read_text()

    assert "scripts/package/finalize-macos-dmg.sh" in workflow
    assert "scripts/package/verify-macos-release-dmg.sh" in workflow
    assert 'staple-macos-dmg.py" --validate-only "${dmg}"' in verify_script
    assert 'spctl -a -vv -t open --context context:primary-signature "${dmg}"' in verify_script
    assert 'staple-macos-dmg.py" --validate-only "${app}"' in verify_script
    assert 'spctl -a -vv -t exec "${app}"' in verify_script
    assert "spctl assess may require stapled notarization ticket" not in workflow

    assert 'xcrun notarytool submit "${DMG_PATH}"' in finalize_script
    assert 'python3 "${ROOT}/scripts/package/staple-macos-dmg.py" "${DMG_PATH}"' in finalize_script
    refresh = (FHD_ROOT / "scripts/package/refresh-macos-dmg-blockmap.cjs").read_text()
    assert 'node "${ROOT}/scripts/package/refresh-macos-dmg-blockmap.cjs" "${DMG_PATH}"' in finalize_script
    assert "buildBlockMap(dmg, 'gzip', `${dmg}.blockmap`)" in refresh
    assert "executeAppBuilderAsJson" not in refresh
    assert not any(
        "generate-update-metadata.mjs" in line
        for line in finalize_script.splitlines()
        if not line.lstrip().startswith("#")
    )


def test_desktop_build_info_requires_and_preserves_full_git_identity(tmp_path: Path) -> None:
    output = tmp_path / "build-info.json"
    git_sha = subprocess.check_output(
        ["git", "-C", str(FHD_ROOT), "rev-parse", "HEAD"], text=True
    ).strip()
    passed = subprocess.run(
        [
            sys.executable,
            str(BUILD_INFO_SCRIPT),
            "--version",
            "1.0.0.0",
            "--git-sha",
            git_sha,
            "--output",
            str(output),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    assert passed.stdout.strip() == git_sha
    payload = json.loads(output.read_text())
    assert payload["schema_version"] == 1
    assert payload["gitSha"] == git_sha
    assert payload["version"] == "1.0.0.0"
    assert payload["releaseId"] == f"xcagi-1.0.0.0-{git_sha}"
    assert isinstance(payload.get("builtAt"), str) and payload["builtAt"].endswith("Z")

    rejected = subprocess.run(
        [
            sys.executable,
            str(BUILD_INFO_SCRIPT),
            "--version",
            "1.0.0.0",
            "--git-sha",
            "dev",
            "--output",
            str(output),
        ],
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    assert "requires a full Git SHA" in rejected.stderr

    original = output.read_bytes()
    stale = "a" * 40 if git_sha != "a" * 40 else "b" * 40
    rejected = subprocess.run(
        [sys.executable, str(BUILD_INFO_SCRIPT), "--version", "1.0.0.0",
         "--git-sha", stale, "--output", str(output)],
        capture_output=True,
        text=True,
    )
    assert rejected.returncode != 0
    assert "differs from checked-out Git HEAD" in rejected.stderr
    assert output.read_bytes() == original


def test_release_workflow_hard_checks_packaged_git_sha_and_version() -> None:
    workflow = RELEASE_WORKFLOW.read_text()
    verify_script = VERIFY_MACOS_DMG.read_text()

    # Both shell variable forms must bind the same quoted artifact identity.
    assert re.search(
        r"^\s*bash scripts/package/verify-macos-release-dmg\.sh\s+"
        r'"\$(?:\{dmg\}|dmg)"\s+"\$(?:\{v\}|v)"\s+'
        r'"\$(?:\{XCAGI_BUILD_SHA\}|XCAGI_BUILD_SHA)"\s*$',
        workflow,
        re.MULTILINE,
    )
    assert 'assert identity.get("gitSha") == sys.argv[3]' in verify_script
    assert 'assert identity.get("version") == sys.argv[2]' in verify_script


def test_download_verifier_accepts_udif_trailer_and_propagates_failures(tmp_path: Path) -> None:
    web_root = tmp_path / "web"
    enterprise = web_root / "enterprise"
    enterprise.mkdir(parents=True)
    exe = enterprise / "XCAGI-Enterprise-Setup-1.0.0.0-x64.exe"
    dmg = enterprise / "XCAGI-Enterprise-1.0.0.0-mac-arm64.dmg"
    exe.write_bytes(b"MZ" + b"\0" * 1022)
    dmg.write_bytes(b"\0" * 512 + b"koly" + b"\0" * 508)

    handler = lambda *args, **kwargs: http.server.SimpleHTTPRequestHandler(
        *args, directory=str(web_root), **kwargs
    )
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    def entry(path: Path) -> dict:
        return {
            "url": f"{base_url}/enterprise/{path.name}",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "size": path.stat().st_size,
            "filename": path.name,
        }

    enterprise_entries = {"win": entry(exe), "mac": [entry(dmg)]}
    manifest = {
        "schema": "xcagi.download_manifest/v1",
        "version": "1.0.0.0",
        "release_ready": True,
        "active_skus": ["enterprise"],
        "frozen_skus": ["personal"],
        "primary_sku": "enterprise",
        "git_sha": "abc123",
        "generated_at": "2026-07-12T00:00:00Z",
        "channels": {
            "auto_update": {
                "base_url": base_url,
                "enterprise": enterprise_entries,
            },
            "official_download": {
                "base_url": base_url,
                "enterprise": enterprise_entries,
            },
        },
    }
    manifest_path = tmp_path / "verify-manifest.json"
    manifest_path.write_text(json.dumps(manifest))

    try:
        passed = subprocess.run(
            ["bash", str(VERIFY_SCRIPT), str(manifest_path)],
            capture_output=True,
            text=True,
        )
        assert passed.returncode == 0, passed.stdout + passed.stderr
        assert passed.stdout.count("REUSE SHA256 already verified") == 2
        assert "PASS: 4" in passed.stdout

        manifest["channels"]["official_download"]["enterprise"]["win"]["sha256"] = "0" * 64
        manifest_path.write_text(json.dumps(manifest))
        failed = subprocess.run(
            ["bash", str(VERIFY_SCRIPT), str(manifest_path)],
            capture_output=True,
            text=True,
        )
        assert failed.returncode == 1
        assert "SHA256 mismatch" in failed.stdout
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
