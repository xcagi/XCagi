import hashlib
import json
import plistlib
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

XC = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(XC / "scripts/package"))
from stage_approved_downloads import packages, stage_approved, select_approved_build, public_cohort_matches


@pytest.fixture
def promotion(tmp_path):
    catalog = json.loads((XC / "config/download_release.json").read_text())
    version = catalog["release_history"][0]["version"]
    artifacts, stage = tmp_path / "artifacts", tmp_path / "stage"
    stage.mkdir()
    rows = []
    for platform, arch, directory, name, public_name in packages(version):
        source = artifacts / directory / name
        source.parent.mkdir(parents=True)
        if platform == "ios":
            with zipfile.ZipFile(source, "w") as ipa:
                ipa.writestr("Payload/Runner.app/Info.plist", plistlib.dumps({
                    "CFBundleIdentifier": "com.xiuci.xcagi.mobile.enterprise",
                    "CFBundleShortVersionString": "2.3.4",
                    "CFBundleVersion": "123",
                }))
        else:
            source.write_bytes(public_name.encode())
        digest = hashlib.sha256(source.read_bytes()).hexdigest()
        receipt = artifacts / "receipts" / directory
        receipt.mkdir(parents=True)
        if platform == "windows":
            (source.parent / "windows-signing-receipt.json").write_text(
                json.dumps(
                    dict(
                        version=version,
                        git_sha="a" * 40,
                        build_run_id="44",
                        build_run_attempt="2",
                        filename=name,
                        sha256=digest,
                        size=source.stat().st_size,
                        signature_status="signed",
                        authenticode_status="Valid",
                        signer_thumbprint="A" * 40,
                        timestamp_thumbprint="B" * 40,
                    )
                )
            )
        if platform == "android":
            receipt = source.parent
            (receipt / "signing.json").write_text('{"signing": "release-signed"}')
        if platform in {"macos", "android"}:
            (receipt / "build-info.txt").write_text(
                f"version={version}\nrun_id=44\nrun_attempt=2\n"
            )
            (receipt / "source-commit.txt").write_text("a" * 40)
            (receipt / "SHA256SUMS").write_text(f"{digest}  {name}\n")
        if platform == "ios":
            (receipt / "ios-candidate.txt").write_text(
                f"product_version={version}\nmarketing_version=2.3.4\nbuild_number=123\nsource_sha={'a' * 40}\nrun_id=44\nrun_attempt=2\ncodesign=verified\nembedded_profile=verified\n"
            )
            (receipt / "ios-candidate.sha256").write_text(f"{digest}  {name}\n")
        if platform == "harmonyos":
            (receipt / "XCAGI-harmony-signed.hap.sha256").write_text(f"{digest}  {name}\n")
        rows.append(
            dict(
                product="xcagi",
                sku="enterprise",
                platform=platform,
                arch=arch,
                channel="official-download",
                source_sha="a" * 40,
                build_run_id="44",
                build_run_attempt=2,
                artifact_sha256=hashlib.sha256(source.read_bytes()).hexdigest(),
                state="accepted",
                signature="signed",
                notarization="accepted",
                evidence={"acceptance": "native-run", "authorization": "release-approval"},
            )
        )
    catalog["release_history"][0]["deliveries"] = rows
    return catalog, artifacts, stage, version, "a" * 40, "44", "2"


def test_originals_for_every_arch_are_staged(promotion):
    _, artifacts, stage, version, *_ = promotion
    stage_approved(*promotion)
    assert {p.name: p.read_bytes() for p in stage.iterdir()} == {
        public_name: (artifacts / directory / source_name).read_bytes()
        for _, _, directory, source_name, public_name in packages(version)
    }


def test_release_without_recorded_deliveries_bootstraps_from_native_receipts(promotion):
    catalog, _, stage, version, *_ = promotion
    catalog["release_history"][0]["deliveries"] = []
    stage_approved(*promotion)
    assert {p.name for p in stage.iterdir()} == {name for *_, name in packages(version)}


def test_bootstrap_still_rejects_a_tampered_receipt(promotion):
    catalog, artifacts, stage, *_ = promotion
    catalog["release_history"][0]["deliveries"] = []
    proof = artifacts / "windows/windows-signing-receipt.json"
    record = json.loads(proof.read_text())
    record["authenticode_status"] = "NotSigned"
    proof.write_text(json.dumps(record))
    with pytest.raises(ValueError):
        stage_approved(*promotion)
    assert not list(stage.iterdir())


def test_bootstrap_accepts_a_declared_unsigned_windows_candidate(promotion):
    catalog, artifacts, stage, *_ = promotion
    catalog["release_history"][0]["deliveries"] = []
    proof = artifacts / "windows/windows-signing-receipt.json"
    record = json.loads(proof.read_text())
    record.update(
        signature_status="unsigned",
        authenticode_status="NotSigned",
        signer_thumbprint="",
        timestamp_thumbprint="",
    )
    proof.write_text(json.dumps(record))
    stage_approved(*promotion)
    assert len(list(stage.iterdir())) == 6


def test_an_older_build_receipt_does_not_hide_the_approved_original(promotion):
    catalog, _, stage, *_ = promotion
    rows = catalog["release_history"][0]["deliveries"]
    rows.append({**rows[0], "source_sha": "b" * 40, "build_run_id": "43"})
    stage_approved(*promotion)
    assert len(list(stage.iterdir())) == 6


def test_website_manifest_does_not_issue_ota_package_identities(promotion):
    catalog, _, stage, version, sha, run, _ = promotion
    root = stage.parent
    enterprise = root / version / "enterprise"
    enterprise.mkdir(parents=True)
    stage_approved(catalog, promotion[1], enterprise, *promotion[3:])
    manifest, pointer = root / "manifest.json", root / "download-release.json"
    subprocess.run(
        [
            sys.executable,
            str(XC / "scripts/package/generate-download-manifest.py"),
            "--official-download-only",
            "--generated-at",
            "2026-12-01T12:00:00Z",
            "--release-dir",
            str(root),
            "--release-subdir",
            version,
            "--version",
            version,
            "--git-sha",
            sha,
            "--build-workflow-run-id",
            run,
            "--output",
            str(manifest),
            "--download-release-output",
            str(pointer),
        ],
        check=True,
    )
    data = json.loads(manifest.read_bytes())
    assert set(data["channels"]) == {"official_download"}
    assert data["generated_at"] == "2026-12-01T12:00:00Z"
    assert "auto_update_base" not in json.loads(pointer.read_bytes())


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source_sha", "b" * 40),
        ("build_run_id", "45"),
        ("build_run_attempt", 1),
        ("state", "candidate"),
        ("state", "withdrawn"),
        ("evidence", {"acceptance": "native-run"}),
        ("signature", "unsigned"),
        ("artifact_sha256", "0" * 64),
        ("arch", "x64"),
        ("channel", "stable-ota"),
        ("notarization", "unknown"),
    ],
)
def test_identity_or_approval_mismatch_writes_nothing(promotion, field, value):
    catalog, _, stage, *_ = promotion
    catalog["release_history"][0]["deliveries"][1][field] = value
    with pytest.raises(ValueError):
        stage_approved(*promotion)
    assert not list(stage.iterdir())


@pytest.mark.parametrize(
    "change", ["missing-platform", "debug-apk", "empty", "tamper", "duplicate"]
)
def test_incomplete_or_false_candidate_leaves_stage_empty(promotion, change):
    catalog, artifacts, stage, version, *_ = promotion
    if change == "missing-platform":
        catalog["release_history"][0]["deliveries"].pop()
    elif change == "debug-apk":
        (artifacts / "android/signing.json").write_text('{"signing": "debug-signed"}')
    else:
        source = next((artifacts / "macos-x64").glob("*.dmg"))
        if change == "duplicate":
            other = source.parent / "extra" / source.name
            other.parent.mkdir()
            other.write_bytes(source.read_bytes())
        else:
            source.write_bytes(b"" if change == "empty" else b"replaced")
    with pytest.raises(ValueError):
        stage_approved(*promotion)
    assert not list(stage.iterdir())


@pytest.mark.parametrize(
    ("path", "field", "replacement"),
    [
        ("windows/windows-signing-receipt.json", "authenticode_status", "NotSigned"),
        ("ios/ios-candidate.txt", "embedded_profile=verified", "embedded_profile=unknown"),
        ("macos-arm64/build-info.txt", "run_attempt=2", "run_attempt=1"),
        ("harmony/XCAGI-harmony-signed.hap.sha256", "XCAGI-harmony-signed.hap", "unsigned.hap"),
    ],
)
def test_native_receipts_must_cover_the_exact_installer(promotion, path, field, replacement):
    _, artifacts, stage, *_ = promotion
    if path.startswith("windows/"):
        proof = artifacts / path
        record = json.loads(proof.read_text())
        record[field] = replacement
        proof.write_text(json.dumps(record))
    else:
        proof = artifacts / "receipts" / path
        proof.write_text(proof.read_text().replace(field, replacement))
    with pytest.raises(ValueError):
        stage_approved(*promotion)
    assert not list(stage.iterdir())


def test_real_workflow_reconciles_approved_builds_and_only_releases_credentials_after_approval():
    workflow = yaml.safe_load((XC.parent / ".github/workflows/publish-release.yml").read_text())
    assert set(workflow[True]) == {"workflow_dispatch", "workflow_run", "push", "schedule"}
    assert workflow[True]["push"]["paths"] == ["xc/config/download_release.json"]
    assert workflow[True]["workflow_run"]["workflows"] == ["Build All Packages"]
    job = workflow["jobs"]["publish"]
    resolver = workflow["jobs"]["resolve-website"]
    assert "github.event.workflow_run.conclusion == 'success'" in resolver["if"]
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in resolver["if"]
    assert "refs/heads/main" in resolver["if"]
    resolve = next(step for step in resolver["steps"] if step.get("id") == "resolve")
    assert "source_version" in resolve["run"]
    assert "status=success" in resolve["run"]
    assert "publication_state" in resolve["run"]
    assert job["needs"] == "resolve-website"
    assert job["if"] == "needs.resolve-website.outputs.ready == 'true'"
    assert job["concurrency"]["group"] == "publish-release-website"
    assert "SERVER_SSH_KEY" not in str(resolver)
    server = workflow["jobs"]["server-auto-update"]
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in server["if"]
    assert "github.event.workflow_run.conclusion == 'success'" in server["if"]
    assert server["environment"] == "production"
    server_steps = server["steps"]
    source_step = server_steps[2]["run"]
    assert "fhd-security-full-scan.yml" not in str(server_steps)
    assert "verify_security_scan_pair.py" not in str(server_steps)
    assert '.conclusion == "success"' in source_step
    assert "git merge-base --is-ancestor" in source_step
    assert "sha256sum" in str(server_steps)
    assert "fhd-pack-release.sh" in str(server_steps)
    assert "fhd-push-release.sh" in str(server_steps)
    assert server_steps[-1]["env"]["FHD_PUSH_APPLY_NOW"] == "1"
    assert server_steps[-1]["env"]["XCMAX_PRESERVE_RELEASE_HISTORY"] == "1"
    assert "FHD_EXPECTED_RELEASE_SHA=%q FHD_EXPECTED_ARTIFACT_SHA256=%q" in server_steps[-1]["run"]
    assert "SERVER_SSH_KEY" not in job["env"]
    steps = job["steps"]
    downloads = [s for s in steps if s.get("name") == "Download accepted artifacts in parallel"]
    assert len(downloads) == 1
    body = downloads[0]["run"]
    assert body.count("steps.identity.outputs.") == 10 and "actions/artifacts/$id/zip" in body
    assert "build-artifacts.json" in body and "shasum -a 256" in body
    gate = next(i for i, s in enumerate(steps) if "stage_approved_downloads.py" in s.get("run", ""))
    assert "--native-release" in steps[gate]["run"]
    assert "stage_desktop_ota.py" in steps[gate]["run"]
    assert "--official-download-only" in steps[gate]["run"]
    assert '"${manifest_channel_args[@]}"' in steps[gate]["run"]
    assert server_steps[-1]["env"]["FHD_PUSH_OFFICIAL_MAIN_RELEASE"] == "1"
    access = [i for i, s in enumerate(steps) if "SERVER_SSH_KEY" in s.get("env", {})]
    assert len(access) == 1 and access[0] > gate
    for step in steps:
        if "run" in step:
            subprocess.run(["bash", "-n"], input=step["run"], text=True, check=True)


@pytest.mark.parametrize("case", [
    "missing-marketing", "empty-marketing", "wrong-marketing", "wrong-build",
    "missing-build", "bad-receipt", "missing-receipt", "wrong-id", "no-plist",
    "two-apps", "bad-zip", "bad-plist",
])
def test_ios_invalid_original_or_version_receipt_leaves_stage_empty(promotion, case):
    catalog, artifacts, stage, *_ = promotion
    source = artifacts / "ios/XCAGI.ipa"
    receipt = artifacts / "receipts/ios"
    proof = receipt / "ios-candidate.txt"
    metadata = {"CFBundleIdentifier": "com.xiuci.xcagi.mobile.enterprise",
                "CFBundleShortVersionString": "2.3.4", "CFBundleVersion": "123"}
    if case == "missing-marketing":
        metadata.pop("CFBundleShortVersionString")
    if case == "empty-marketing":
        metadata["CFBundleShortVersionString"] = ""
    if case == "wrong-marketing":
        metadata["CFBundleShortVersionString"] = "9.0.0"
    if case == "wrong-build":
        metadata["CFBundleVersion"] = "1"
    if case == "missing-build":
        metadata.pop("CFBundleVersion")
    if case == "bad-receipt":
        proof.write_text(proof.read_text().replace("build_number=123", "build_number=0"))
    if case == "missing-receipt":
        proof.write_text(proof.read_text().replace("marketing_version=2.3.4\n", ""))
    if case == "wrong-id":
        metadata["CFBundleIdentifier"] = "example.test"
    if case == "bad-zip":
        source.write_bytes(b"not zip")
    else:
        with zipfile.ZipFile(source, "w") as ipa:
            if case != "no-plist":
                ipa.writestr("Payload/Runner.app/Info.plist",
                             b"not plist" if case == "bad-plist" else plistlib.dumps(metadata))
            if case == "two-apps":
                ipa.writestr("Payload/Other.app/Info.plist", plistlib.dumps(metadata))
    # Bind the mutated original to its receipt and approved digest, so that
    # the version check, not a mismatched hash, must reject it.
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    (receipt / "ios-candidate.sha256").write_text(f"{digest}  XCAGI.ipa\n")
    next(row for row in catalog["release_history"][0]["deliveries"]
         if row["platform"] == "ios")["artifact_sha256"] = digest
    with pytest.raises(ValueError, match="iOS"):
        stage_approved(*promotion)
    assert not list(stage.iterdir())


def test_automatic_promotion_uses_only_the_complete_approved_original(promotion):
    catalog, artifacts, stage, version, sha, run, attempt = promotion
    assert select_approved_build(catalog) == (version, sha, run, attempt)
    stage_approved(*promotion, require_approved=True)
    assert len(list(stage.iterdir())) == 6


@pytest.mark.parametrize("change", ["empty", "missing", "unsigned", "wrong-attempt",
                                    "unapproved", "candidate", "withdrawn", "mac-notarization"])
def test_auto_does_not_promote_incomplete_or_unapproved_cohorts(promotion, change):
    catalog, _, stage, *_ = promotion
    release = catalog["release_history"][0]
    rows = release["deliveries"]
    if change == "empty":
        rows.clear()
    elif change == "missing":
        rows.pop()
    elif change == "unsigned":
        rows[0]["signature"] = "unsigned"
    elif change == "wrong-attempt":
        rows[0]["build_run_attempt"] = 3
    elif change == "unapproved":
        rows[0]["evidence"].pop("authorization")
    elif change == "candidate":
        rows[0]["state"] = "candidate"
    elif change == "withdrawn":
        release["publication_state"] = "withdrawn"
    else:
        rows[1]["notarization"] = "unknown"
    assert select_approved_build(catalog) is None
    with pytest.raises(ValueError):
        stage_approved(*promotion, require_approved=True)
    assert not list(stage.iterdir())


def test_auto_rejects_ambiguous_approved_builds(promotion):
    catalog, _, stage, *_ = promotion
    rows = catalog["release_history"][0]["deliveries"]
    rows.extend([{**row, "source_sha": "b" * 40, "build_run_id": "45"} for row in rows])
    with pytest.raises(ValueError, match="multiple authorized"):
        select_approved_build(catalog)
    assert not list(stage.iterdir())


def test_automatic_reconciliation_skips_only_the_exact_public_cohort(promotion):
    catalog, _, _, version, sha, run, attempt = promotion
    identity = (version, sha, run, attempt)
    pointer = dict(download_version=version, git_sha=sha, build_workflow_run_id=run, release_ready=True)
    names = {(p, a): name for p, a, _, _, name in packages(version)}
    entries = {}
    for row in catalog["release_history"][0]["deliveries"]:
        name = names[row["platform"], row["arch"]]
        entry = dict(filename=name, sha256=row["artifact_sha256"],
                     url=f"https://xiu-ci.com/xcagi-v{version}/enterprise/{name}")
        platform = row["platform"]
        if platform == "macos":
            entries.setdefault("mac", []).append(entry)
        else:
            entries[{"windows": "win", "harmonyos": "harmony"}.get(platform, platform)] = entry
    manifest = dict(version=version, git_sha=sha, build_workflow_run_id=run, release_ready=True,
                    channels={"official_download": {"enterprise": entries}})
    assert public_cohort_matches(catalog, identity, pointer, manifest)
    entries["win"]["sha256"] = "0" * 64
    assert not public_cohort_matches(catalog, identity, pointer, manifest)


def test_native_release_without_device_or_manual_approval(promotion):
    catalog, _, stage, *_ = promotion
    catalog["release_history"][0]["deliveries"] = []
    stage_approved(*promotion, native_release=True)
    assert len(list(stage.iterdir())) == 6


def test_native_release_accepts_declared_unsigned_windows(promotion):
    catalog, artifacts, stage, *_ = promotion
    catalog["release_history"][0]["deliveries"] = []
    proof = artifacts / "windows/windows-signing-receipt.json"
    record = json.loads(proof.read_text())
    record.update(
        signature_status="unsigned",
        authenticode_status="NotSigned",
        signer_thumbprint="",
        timestamp_thumbprint="",
    )
    proof.write_text(json.dumps(record))
    stage_approved(*promotion, native_release=True)
    assert len(list(stage.iterdir())) == 6


def test_native_release_rejects_conflicting_catalog_bytes(promotion):
    catalog, _, stage, *_ = promotion
    catalog["release_history"][0]["deliveries"][0]["artifact_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="recorded native installer"):
        stage_approved(*promotion, native_release=True)
    assert not list(stage.iterdir())


@pytest.mark.parametrize("fault", ["none", "wrong-key", "zip-digest", "feed-digest"])
def test_unified_desktop_ota_uses_original_receipts_and_client_signature(promotion, monkeypatch, fault):
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    import stage_desktop_ota as ota

    catalog, artifacts, stage, version, sha, run, attempt = promotion
    stage_approved(*promotion, native_release=True)
    # This isolated fixture tests receipt/metadata logic, not native Apple codesign.
    monkeypatch.setattr(ota, "verify_mac_zip", lambda *args: None)
    for directory, filename, feed in (
        ("windows", f"XCAGI-Enterprise-Setup-{version}-x64.exe", "latest.yml"),
        ("macos-arm64", f"XCAGI-Enterprise-{version}-mac-arm64.zip", "latest-mac.yml"),
        ("macos-x64", f"XCAGI-Enterprise-{version}-mac-x64.zip", "latest-mac.yml"),
    ):
        path = artifacts / directory / filename
        if directory.startswith("macos"):
            path.write_bytes(filename.encode())
            proof = artifacts / "receipts" / directory / "SHA256SUMS"
            with proof.open("a") as stream:
                stream.write(hashlib.sha256(path.read_bytes()).hexdigest() + "  " + filename + "\n")
        digest = base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode()
        (path.parent / feed).write_text(yaml.safe_dump({
            "version": version.rsplit(".", 1)[0], "productVersion": version,
            "buildSha": sha, "releaseId": f"xcagi-{version}-{sha}",
            "sha512": digest, "path": filename,
            "files": [{"url": filename, "sha512": digest, "size": path.stat().st_size}],
        }))
        if directory == "macos-x64" and fault == "zip-digest":
            path.write_bytes(b"tampered")
        if directory == "macos-x64" and fault == "feed-digest":
            doc = yaml.safe_load((path.parent / feed).read_text())
            doc["files"][0]["sha512"] = "bad"
            (path.parent / feed).write_text(yaml.safe_dump(doc))
    key = Ed25519PrivateKey.generate()
    public = (Ed25519PrivateKey.generate() if fault == "wrong-key" else key).public_key()
    pem = public.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    args = (artifacts, stage, version, sha, run, attempt, "2026-12-09T02:00:00Z", key, pem)
    if fault != "none":
        with pytest.raises(ValueError):
            ota.stage_ota(*args)
        assert not (stage / "latest.yml").exists()
        assert not (stage / "latest-mac.yml").exists()
        return
    ota.stage_ota(*args)
    for feed, count in (("latest.yml", 1), ("latest-mac.yml", 2)):
        body, sig = (stage / feed).read_text().rstrip().rsplit("\nsignature: ed25519:", 1)
        public.verify(base64.b64decode(sig), body.encode())
        data = yaml.safe_load(body)
        assert data["buildSha"] == sha and data["productVersion"] == version
        assert len(data["files"]) == count and data["forceUpgrade"] is False
        for row in data["files"]:
            name = row["url"].rsplit("/", 1)[-1]
            assert (stage / name).is_file()
            assert row["sha512"] == ota.sha512(stage / name)


@pytest.mark.parametrize("mode", ["missing", "paired", "partial", "stale"])
def test_publish_channel_selection_and_stable_targets(tmp_path, mode):
    """Run the actual shell channel/target decisions with a synthetic signer."""
    import os

    workflow = yaml.safe_load((XC.parent / ".github/workflows/publish-release.yml").read_text())
    steps = workflow["jobs"]["publish"]["steps"]
    stage_step = next(s["run"] for s in steps if s.get("name") == "Stage installers and generate manifests")
    publish_step = next(s["run"] for s in steps if s.get("name") == "Publish to the server")
    start = stage_step.index('manifest_channel_args=(--official-download-only)')
    end = stage_step.index("unset XCAGI_UPDATE_ED25519_PRIVATE_KEY") + len("unset XCAGI_UPDATE_ED25519_PRIVATE_KEY")
    target_start = publish_step.index("# Include each existing website consumer")
    target_end = publish_step.index("export XCMAX_PUBLIC_SITE_LIVE_ROOTS", target_start)
    script = """set -euo pipefail
stage=stage/xcagi-v$VERSION/enterprise
mkdir -p "$stage"
if [[ "$MODE" == stale ]]; then printf stale > "$stage/latest.yml"; fi
python3() {
  printf signed > "$stage/latest.yml"
  if [[ "$MODE" == paired ]]; then printf signed > "$stage/latest-mac.yml"; fi
}
""" + stage_step[start:end] + """
printf '%s\\n' "${manifest_channel_args[@]}" > stage/args
ota=0
if [[ -f "$stage/latest.yml" || -f "$stage/latest-mac.yml" ]]; then
  test -s "$stage/latest.yml"
  test -s "$stage/latest-mac.yml"
  ota=1
fi
official=/official
stable=/stable
""" + publish_step[target_start:target_end]
    result = subprocess.run(
        ["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True,
        env=dict(os.environ, MODE=mode, VERSION="1.2.3.4", RELEASE_SHA="a" * 40,
                 RUN_ID="1", RUN_ATTEMPT="1", BUILT_AT="2026-12-09T00:00:00Z",
                 GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
                 XCAGI_UPDATE_ED25519_PRIVATE_KEY="" if mode in {"missing", "stale"} else "synthetic"),
    )
    if mode in {"partial", "stale"}:
        assert result.returncode != 0
        assert not (tmp_path / "stage/targets").exists()
        return
    assert result.returncode == 0, result.stderr
    args = (tmp_path / "stage/args").read_text().splitlines()
    targets = (tmp_path / "stage/targets").read_text().splitlines()
    expected = ["/official/manifest.json", "/official/download-release.json"]
    if mode == "missing":
        assert args == ["--official-download-only"]
    else:
        assert args == ["--auto-update-base", "https://xiu-ci.com/xcagi-v1.2.3.4"]
        expected += ["/stable/download-release.json", "/stable/manifest.json",
                     "/stable/enterprise/latest.yml", "/stable/enterprise/latest-mac.yml"]
    assert targets == expected
