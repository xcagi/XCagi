"""Validate Android candidate signing, archival and published CI receipts."""

import hashlib
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "count, rows, config, expected",
    [
        ("1", ["Signer #1 certificate SHA-256 digest: {digest}"], "debug", True),
        ("1", ["V2 Signer: certificate SHA-256 digest: {digest}"], "debug", True),
        (
            "1",
            [
                "V2 Signer: certificate SHA-256 digest: {digest}",
                "V3.1 Signer: certificate SHA-256 digest: {digest}",
            ],
            "debug",
            True,
        ),
        ("1", ["V2 Signer: certificate SHA-256 digest: {other}"], "debug", False),
        ("2", ["V2 Signer: certificate SHA-256 digest: {digest}"], "debug", False),
        ("", ["V2 Signer: certificate SHA-256 digest: {digest}"], "debug", False),
        ("1", [], "debug", False),
        ("1", ["V2 Signer: public key SHA-256 digest: {digest}"], "debug", False),
        (
            "1",
            [
                "V2 Signer: certificate SHA-256 digest: {digest}",
                "V3 Signer: certificate SHA-256 digest: {other}",
            ],
            "debug",
            False,
        ),
        (
            "1",
            [
                "Signer #1 certificate SHA-256 digest: {digest}",
                "Signer #2 certificate SHA-256 digest: {digest}",
            ],
            "debug",
            False,
        ),
        (
            "1",
            [
                "V2 Signer: certificate SHA-256 digest: {digest}",
                "V3 Signer: certificate SHA-256 digest: malformed",
            ],
            "debug",
            False,
        ),
        ("1", ["V2 Signer: certificate SHA-256 digest: {digest}"], "release", False),
    ],
)
def test_android_candidate_signer_requires_matching_debug_certificate(
    tmp_path, count, rows, config, expected
):
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/fhd-ci-mobile-flutter.yml").read_text()
    )
    step = next(
        step
        for step in workflow["jobs"]["test-and-apk"]["steps"]
        if step.get("name") == "Verify APK bytes and the generated test certificate"
    )
    assert not step.get("continue-on-error")
    assert 'test "$(git rev-parse HEAD)" = "$GITHUB_SHA"' in step["run"]
    assert '"$apksigner" verify --verbose --print-certs "$apk"' in step["run"]
    script = ROOT / "xc/mobile-flutter-poc/scripts/verify_android_candidate_signer.py"
    assert "python3 scripts/verify_android_candidate_signer.py" in step["run"]
    digest = "317fb6af3e999d03a2953e40833f7c5a4801bfe04ad1e3f5b0e4bfbd5fa196ba"
    gradle_report = tmp_path / "gradle.txt"
    apk_report = tmp_path / "signer.txt"
    gradle_report.write_text(
        f"Variant: release\nConfig: {config}\nSHA-256: "
        + ":".join(digest[i:i + 2].upper() for i in range(0, 64, 2))
        + "\n"
    )
    lines = [f"Number of signers: {count}"] if count else []
    lines += [row.format(digest=digest, other="0" * 64) for row in rows]
    apk_report.write_text("\n".join(lines) + "\n")
    result = subprocess.run(
        [sys.executable, str(script), str(gradle_report), str(apk_report)],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is expected, result.stdout + result.stderr


@pytest.mark.parametrize(
    "gradle_config, certificate, subject, valid",
    [
        ("release", b"test public certificate", "CN=Enterprise Test", True),
        ("release", b"another public certificate", "CN=Enterprise Test", False),
        ("release", b"test public certificate", "CN=Android Debug", False),
        ("release", b"test public certificate", "", False),
        ("release", b"test public certificate", "   ", False),
        ("release", b"test public certificate", "CN=Enterprise Test\nSigner #2 certificate DN: CN=Other", False),
        ("debug", b"test public certificate", "CN=Enterprise Test", False),
    ],
)
def test_build_all_android_signer_receipt(tmp_path, gradle_config, certificate, subject, valid):
    workflow = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())
    steps = workflow["jobs"]["mobile-android"]["steps"]
    build = next(step for step in steps if step.get("name") == "Build and verify candidate APK")
    upload = next(step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@"))
    assert not build.get("continue-on-error") and not upload.get("if")
    assert build["working-directory"] == "xc/mobile-flutter-poc"
    run = build["run"]
    assert run.index("flutter build apk --release") < run.index('"$apksigner" verify --verbose --print-certs "$apk"')
    assert "keytool -exportcert" in run and "-alias \"$XCAGI_ANDROID_KEY_ALIAS\"" in run
    assert 'certificate_args=(--release-certificate "$RUNNER_TEMP/candidate-signer.der")' in run
    assert '"${certificate_args[@]}"' in run
    assert "python3 scripts/verify_android_candidate_signer.py" in run
    assert ':app:signingReport' in run
    stage = next(step for step in steps if step.get("name") == "Stage verified Android candidate for archival")
    assert steps.index(build) < steps.index(stage) < steps.index(upload)
    assert 'sha256sum app-release.apk' in stage["run"]
    assert upload["with"]["name"] == "xcagi-android-apk"
    assert upload["with"]["path"] == "${{ runner.temp }}/android-candidate/"
    assert upload["with"]["if-no-files-found"] == "error"

    digest = hashlib.sha256(b"test public certificate").hexdigest()
    gradle = tmp_path / "gradle.txt"
    gradle.write_text(f"Variant: release\nConfig: {gradle_config}\nSHA-256: {digest}\n")
    apk = tmp_path / "signer.txt"
    apk.write_text(
        f"Number of signers: 1\nSigner #1 certificate SHA-256 digest: {digest}\n"
        + (f"Signer #1 certificate DN: {subject}\n" if subject else "")
    )
    cert = tmp_path / "alias.der"
    cert.write_bytes(certificate)
    script = ROOT / "xc/mobile-flutter-poc/scripts/verify_android_candidate_signer.py"
    result = subprocess.run(
        [sys.executable, str(script), str(gradle), str(apk), "--release-certificate", str(cert)],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is valid, result.stderr
    if valid:
        assert json.loads(result.stdout) == {"signing": "release-signed", "signer_sha256": digest}


@pytest.mark.parametrize(
    ("private", "signing", "include_apk"),
    [("false", "release-signed", False), ("true", "release-signed", True),
     ("false", "debug-signed", True), ("true", "debug-signed", True),
     ("", "release-signed", False), ("false", "unrecognized", False)],
)
def test_candidate_apk_archive_keeps_only_authorized_bytes(tmp_path, private, signing, include_apk):
    steps = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())["jobs"]["mobile-android"]["steps"]
    stage = next(step for step in steps if step.get("name") == "Stage verified Android candidate for archival")
    assert stage["env"]["PRIVATE_REPOSITORY"] == "${{ github.event.repository.private }}"
    uploads = [step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
    assert len(uploads) == 1 and steps.index(stage) < steps.index(uploads[0])
    assert uploads[0]["with"]["path"] == "${{ runner.temp }}/android-candidate/"
    assert not stage.get("continue-on-error") and not uploads[0].get("if")
    source = tmp_path / "build/app/outputs/flutter-apk/app-release.apk"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"selected candidate bytes")
    receipt = {"signing": signing, "signer_sha256": "b" * 64}
    (tmp_path / "android-candidate-signing.json").write_text(json.dumps(receipt))
    result = subprocess.run(
        ["bash", "-c", stage["run"]], cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, "PRIVATE_REPOSITORY": private, "RUNNER_TEMP": str(tmp_path),
             "PRODUCT_VERSION": "1.0.0.8", "GITHUB_SHA": "a" * 40,
             "GITHUB_RUN_ID": "123456", "GITHUB_RUN_ATTEMPT": "2"},
    )
    output = tmp_path / "android-candidate"
    if signing == "unrecognized":
        assert result.returncode != 0 and not (output / "app-release.apk").exists()
        return
    assert result.returncode == 0, result.stderr
    allowed = {"SHA256SUMS", "signing.json", "source-commit.txt", "build-info.txt"}
    if include_apk:
        allowed.add("app-release.apk")
        assert (output / "app-release.apk").read_bytes() == source.read_bytes()
    assert {p.name for p in output.iterdir()} == allowed
    assert (output / "SHA256SUMS").read_text() == f"{hashlib.sha256(source.read_bytes()).hexdigest()}  app-release.apk\n"
    assert json.loads((output / "signing.json").read_text()) == receipt
    assert (output / "source-commit.txt").read_text() == "a" * 40 + "\n"
    assert (output / "build-info.txt").read_text() == "version=1.0.0.8\nrun_id=123456\nrun_attempt=2\n"


@pytest.mark.parametrize("variant", ["valid", "wrong_product", "wrong_code", "wrong_package", "wrong_hash", "wrong_receipt"])
@pytest.mark.parametrize(("private", "signing"), [
    ("false", "release-signed"), ("true", "release-signed"), ("false", "debug-signed"),
])
def test_archived_android_identity_comes_from_the_original_apk(tmp_path, variant, private, signing):
    job = yaml.safe_load((ROOT / ".github/workflows/build-all-packages.yml").read_text())["jobs"]["mobile-android"]
    steps = job["steps"]
    build = next(s for s in steps if s.get("id") == "assemble")
    stage = next(s for s in steps if s.get("name") == "Stage verified Android candidate for archival")
    verify = next(s for s in steps if s.get("name") == "Verify the archived APK package and version")
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert steps.index(build) < steps.index(stage) < steps.index(verify) < steps.index(upload)
    assert build["env"]["XCAGI_ANDROID_VERSION_NAME"] == verify["env"]["EXPECTED_VERSION_NAME"]
    assert verify["env"]["EXPECTED_VERSION_CODE"] == "${{ steps.assemble.outputs.version_code }}"
    assert "export XCAGI_ANDROID_VERSION_CODE" in build["run"]
    assert not verify.get("continue-on-error") and not upload.get("if")

    apk = tmp_path / "build/app/outputs/flutter-apk/app-release.apk"
    apk.parent.mkdir(parents=True)
    apk.write_bytes(b"frozen apk fixture")
    output = tmp_path / "android-candidate"
    (tmp_path / "android-candidate-signing.json").write_text(json.dumps({"signing": signing}))
    stage_env = {**os.environ, "RUNNER_TEMP": str(tmp_path), "PRIVATE_REPOSITORY": private,
                 "PRODUCT_VERSION": "1.0.0.9", "GITHUB_SHA": "a" * 40,
                 "GITHUB_RUN_ID": "123456", "GITHUB_RUN_ATTEMPT": "1"}
    subprocess.run(["bash", "-c", stage["run"]], cwd=tmp_path, env=stage_env, check=True)
    if variant == "wrong_hash":
        apk.write_bytes(b"different apk")
    if variant == "wrong_receipt":
        (output / "build-info.txt").write_text("version=1.0.0.8\n")
    old = (output / "build-info.txt").read_text()
    app_id = "com.xiuci.xcagi.mobile.enterprise" if variant != "wrong_package" else "other.application"
    version = "1.0.0.8" if variant == "wrong_product" else "1.0.0.9"
    code = "1235" if variant == "wrong_code" else "1234"
    aapt = tmp_path / "build-tools/35.0.0/aapt"
    aapt.parent.mkdir(parents=True)
    aapt.write_text("#!/bin/sh\ncat <<'EOF'\n"
                    f"package: name='{app_id}' versionCode='{code}' versionName='{version}'\nEOF\n")
    aapt.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", verify["run"]], cwd=tmp_path, capture_output=True,
        env={**os.environ, "ANDROID_HOME": str(tmp_path), "RUNNER_TEMP": str(tmp_path),
             "EXPECTED_VERSION_NAME": "1.0.0.9", "EXPECTED_VERSION_CODE": "1234"},
    )
    assert (result.returncode == 0) == (variant == "valid")
    expected = old + ("application_id=com.xiuci.xcagi.mobile.enterprise\nversion_code=1234\n"
                      if variant == "valid" else "")
    assert (output / "build-info.txt").read_text() == expected
    if variant != "valid":
        return
    archive = tmp_path / "android.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        for path in output.iterdir():
            bundle.write(path, arcname=path.name)
    restored = tmp_path / "restored"
    with zipfile.ZipFile(archive) as bundle:
        bundle.extractall(restored)
    apks = {"XCAGI-Android-1.0.0.9.apk"}
    if private == "true" or signing == "debug-signed":
        apks.add("app-release.apk")
    assert {path.name for path in restored.glob("*.apk")} == apks
    check = ["sha256sum", "--strict", "--check", "SHA256SUMS"]
    subprocess.run(check, cwd=restored, check=True)
    for name in apks:
        original = (restored / name).read_bytes()
        (restored / name).write_bytes(original + b"tamper")
        assert subprocess.run(check, cwd=restored).returncode != 0
        (restored / name).unlink()
        assert subprocess.run(check, cwd=restored).returncode != 0
        (restored / name).write_bytes(original)
