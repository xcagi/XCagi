from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

from scripts.dev.verify_version_anchors import ANCHORS, PRODUCT_VERSION, canonical_version

ROOT = Path(__file__).resolve().parents[2]
PROJECT = ROOT / "mobile-flutter-poc"
SPEC = importlib.util.spec_from_file_location(
    "harmony_builder", PROJECT / "scripts/build_harmony_hap.py"
)
assert SPEC and SPEC.loader
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def hap(path: Path, **overrides: object) -> Path:
    app = json.loads((PROJECT / "ohos/AppScope/app.json5").read_text())["app"]
    app.update(versionName=canonical_version())
    app.update(overrides)
    elf = b"\x7fELF\x02\x01" + b"\0" * 12 + b"\xb7\x00"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("module.json", json.dumps({"app": app}))
        for name in ("libapp.so", "libflutter.so", "libsqlite3.so"):
            archive.writestr(f"libs/arm64-v8a/{name}", elf)
        archive.writestr(
            "resources/rawfile/flutter_assets/NativeAssetsManifest.json",
            json.dumps(
                {
                    "native-assets": {
                        "ohos_arm64": {
                            "package:sqlite3/src/ffi/libsqlite3.g.dart": [
                                "absolute",
                                "libsqlite3.so",
                            ]
                        }
                    }
                }
            ),
        )
    return path


def test_harmony_candidate_is_registered_without_claiming_artifact_acceptance():
    catalog = json.loads((ROOT / "config/download_release.json").read_text())
    candidates = [
        row for row in catalog["release_history"] if row["version"] == canonical_version()
    ]
    assert len(candidates) == 1
    candidate = candidates[0]
    if candidate["publication_scope"] == "para-nightly":
        assert "HarmonyOS" in candidate["platforms"]
        assert candidate["provenance"]["repository"] == "xcagi/XCagi"
    else:
        assert candidate["publication_scope"] == "harmonyos-arm64-unsigned-candidate"
        assert candidate["provenance"]["artifact_reconciliation"] == "pending"
    assert candidate["publication_state"] == "candidate"
    assert not candidate.get("deliveries")
    assert not catalog["release_ready"]
    assert "harmonyos" not in catalog["artifacts"]["enterprise"]


def test_harmony_runner_version_is_a_shared_product_anchor():
    app = json.loads((PROJECT / "ohos/AppScope/app.json5").read_text())["app"]
    assert app["versionName"] == canonical_version()
    assert any(
        path == "mobile-flutter-poc/ohos/AppScope/app.json5" and kind == PRODUCT_VERSION
        for path, _, kind in ANCHORS
    )


@pytest.mark.parametrize(
    "overrides", [{"versionName": "0.0.0.0"}, {"versionCode": 1}, {"bundleName": "other.bundle"}]
)
def test_hap_rejects_another_product_version_build_or_bundle(tmp_path, overrides):
    with pytest.raises(ValueError, match="candidate"):
        builder.validate_hap(hap(tmp_path / "wrong.hap", **overrides))


def test_hap_accepts_the_exact_runner_identity(tmp_path):
    builder.validate_hap(hap(tmp_path / "candidate.hap"))


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "xc"
    project = root / "mobile-flutter-poc"
    for path in ("config/download_release.json", "mobile-flutter-poc/ohos/AppScope/app.json5"):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / path).read_bytes())
    monkeypatch.setattr(builder, "PROJECT", project)
    return project


@pytest.mark.parametrize("change", [None, "foreign_repo", "missing_source", "not_listed",
                                    "wrong_platform_type", "duplicate", "unknown_scope", "not_release"])
def test_daily_harmony_registration_requires_platform_and_source(project, change):
    path = project.parent / "config/download_release.json"
    catalog = json.loads(path.read_text())
    row = {"version": canonical_version(), "kind": "release", "publication_scope": "para-nightly",
           "publication_state": "candidate", "platforms": ["Android", "HarmonyOS"],
           "provenance": {"repository": "xcagi/XCagi", "integrated_main": "a" * 40}}
    catalog["release_history"] = [row]
    if change == "foreign_repo":
        row["provenance"]["repository"] = "example/other"
    elif change == "missing_source":
        del row["provenance"]["integrated_main"]
    elif change == "not_listed":
        row["platforms"] = ["Android"]
    elif change == "wrong_platform_type":
        row["platforms"] = "HarmonyOS"
    elif change == "duplicate":
        catalog["release_history"].append(row.copy())
    elif change == "unknown_scope":
        row["publication_scope"] = "other"
    elif change == "not_release":
        row["kind"] = "note"
    path.write_text(json.dumps(catalog))
    if change is None:
        assert builder.candidate_identity()["version_name"] == row["version"]
    else:
        with pytest.raises(ValueError, match="candidate"):
            builder.candidate_identity()


def test_standalone_harmony_registration_remains_supported(project):
    path = project.parent / "config/download_release.json"
    catalog = json.loads(path.read_text())
    catalog["release_history"] = [{"version": canonical_version(), "publication_state": "candidate",
                                   "publication_scope": "harmonyos-arm64-unsigned-candidate"}]
    path.write_text(json.dumps(catalog))
    assert builder.candidate_identity()["version_name"] == canonical_version()


@pytest.mark.parametrize(
    "mutation",
    ["runner_version", "catalog_version", "candidate_missing", "published", "invalid_code"],
)
def test_build_fails_before_toolchain_for_catalog_or_runner_drift(project, mutation):
    app_path = project / "ohos/AppScope/app.json5"
    catalog_path = project.parent / "config/download_release.json"
    app, catalog = json.loads(app_path.read_text()), json.loads(catalog_path.read_text())
    if mutation == "runner_version":
        app["app"]["versionName"] = "0.0.0.0"
    elif mutation == "catalog_version":
        catalog["version_lock"] = "0.0.0.0"
    elif mutation == "candidate_missing":
        catalog["release_history"] = []
    elif mutation == "published":
        catalog["release_history"][0]["publication_state"] = "published"
    else:
        app["app"]["versionCode"] = 0
    app_path.write_text(json.dumps(app))
    catalog_path.write_text(json.dumps(catalog))
    with pytest.raises(ValueError, match="candidate"):
        builder.candidate_identity()


def test_ci_resolves_the_catalog_filename_without_a_toolchain(tmp_path):
    workflow = yaml.load(
        (ROOT.parent / ".github/workflows/fhd-ci-mobile-flutter.yml").read_text(),
        Loader=yaml.BaseLoader,
    )
    job = workflow["jobs"]["harmony-hap-candidate"]
    assert "HAP_BASENAME" not in job["env"]
    command = next(
        step["run"]
        for step in job["steps"]
        if step.get("name") == "Resolve HarmonyOS candidate from the release SSOT"
    )
    env_file = tmp_path / "env"
    subprocess.run(
        ["bash", "-e", "-c", command],
        cwd=PROJECT,
        env={**os.environ, "GITHUB_ENV": str(env_file)},
        check=True,
    )
    identity = builder.candidate_identity()
    assert env_file.read_text().strip() == (
        f"HAP_BASENAME=XCAGI-HarmonyOS-{identity['version_name']}-arm64-"
        f"{identity['version_code']}-unsigned.hap"
    )
    failed_python = tmp_path / "python3"
    failed_python.write_text("#!/bin/sh\nexit 1\n")
    failed_python.chmod(0o755)
    env_file.unlink()
    result = subprocess.run(
        ["bash", "-e", "-c", command],
        cwd=PROJECT,
        env={**os.environ, "GITHUB_ENV": str(env_file), "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
    )
    assert result.returncode != 0 and not env_file.exists()


def test_build_uses_runner_code_and_records_verified_bytes(project, tmp_path, monkeypatch):
    app_path = project / "ohos/AppScope/app.json5"
    app = json.loads(app_path.read_text())
    app["app"]["versionCode"] += 1
    app_path.write_text(json.dumps(app))
    for name in ("pubspec.yaml", "pubspec.lock", ".metadata", ".flutter-version"):
        (project / name).write_bytes((PROJECT / name).read_bytes())
    for name in ("android", "assets", "lib"):
        (project / name).mkdir()
    flutter = tmp_path / "sdk/bin/flutter"
    clang = tmp_path / "native/llvm/bin/clang"
    for tool in (flutter, clang):
        tool.parent.mkdir(parents=True)
        tool.touch()
    native = tmp_path / "native"
    (native / "sysroot").mkdir()
    output = tmp_path / "output/candidate.hap"
    invocations = []

    def run(*args, cwd):
        invocations.append(args)
        if args[1:3] == ("build", "hap"):
            result = cwd / builder.HAP
            result.parent.mkdir(parents=True)
            hap(
                result,
                versionName=args[args.index("--build-name") + 1],
                versionCode=int(args[args.index("--build-number") + 1]),
            )

    monkeypatch.setattr(builder, "run", run)
    monkeypatch.setattr(builder, "stage_sqlite", lambda *_: None)

    def git_output(_, *args):
        if args[0] == "status":
            assert args == ("status", "--porcelain")  # Include the catalog outside mobile/.
            return " M xc/config/download_release.json"
        return "a" * 40

    monkeypatch.setattr(builder, "git_output", git_output)
    monkeypatch.setenv("GITHUB_RUN_ID", "12345")
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "build_harmony_hap.py",
            "--flutter",
            str(flutter),
            "--native-sdk",
            str(native),
            "--output",
            str(output),
        ],
    )
    builder.main()
    info = json.loads(output.with_suffix(".hap.build-info.json").read_text())
    assert info["version_name"] == canonical_version()
    assert info["version_code"] == app["app"]["versionCode"]
    assert info["source_commit"] == "a" * 40 and info["source_dirty"] is True
    assert info["build_run_id"] == "12345"
    assert (info["state"], info["signature"], info["acceptance"]) == (
        "candidate",
        "unsigned",
        "pending",
    )
    assert info["sha256"] == hashlib.sha256(output.read_bytes()).hexdigest()
    assert output.with_suffix(".hap.sha256").read_text().split()[0] == info["sha256"]
    assert "--no-codesign" in invocations[-1]


def harmony_upload_job():
    workflow = yaml.load(
        (ROOT.parent / ".github/workflows/build-all-packages.yml").read_text(),
        Loader=yaml.BaseLoader,
    )
    return workflow["jobs"]["mobile-ohos"]["steps"]


def test_all_packages_uploads_exact_harmony_evidence():
    steps = harmony_upload_job()
    verify = next(i for i, step in enumerate(steps) if step.get("name") == "Verify HarmonyOS candidate evidence")
    upload = next(i for i, step in enumerate(steps) if step.get("uses") == "actions/upload-artifact@v4")
    sign = next(i for i, step in enumerate(steps) if step.get("name") == "Sign HAP with AGC certificate")
    assert sign < verify < upload
    config = steps[upload]["with"]
    assert config["path"].splitlines() == [
        "xc/dist/XCAGI-harmony-unsigned.hap",
        "xc/dist/XCAGI-harmony-unsigned.hap.sha256",
        "xc/dist/XCAGI-harmony-unsigned.hap.build-info.json",
        "xc/dist/XCAGI-harmony-signed.hap.sha256",
    ]
    assert config["if-no-files-found"] == "error"
    originals = [s for s in steps if s.get("with", {}).get("path") == "xc/dist/XCAGI-harmony-signed.hap"]
    assert len(originals) == 1
    original = originals[0]
    assert steps.index(original) > upload
    assert original["if"] == "hashFiles('xc/dist/XCAGI-harmony-signed.hap.sha256') != ''"
    assert original["with"]["name"] == "xcagi-harmony-signed-hap"
    assert original["with"]["if-no-files-found"] == "error"
    assert all(not step.get("continue-on-error") for step in (steps[sign], steps[verify], steps[upload], original))
    assert "scripts/release/verify_harmony_candidate.sh" in steps[sign]["run"]


@pytest.mark.parametrize("mode", ["verified", "failed", "missing_chain", "missing_profile"])
def test_signed_hap_receipt_requires_native_verification(tmp_path, mode):
    package = tmp_path / "candidate.hap"
    package.write_bytes(b"test package")
    receipt = package.with_suffix(".hap.sha256")
    receipt.write_text("obsolete")
    java = tmp_path / "java"
    java.write_text(
        "#!/usr/bin/env bash\nset -eu\n"
        '[[ "$1" == -jar && "$2" == sdk.jar && "$3" == verify-app && "$4" == -inFile ]]\n'
        '[[ -s "$5" && "$6" == -outCertChain && "$8" == -outProfile ]]\n'
        '[[ "$MODE" != failed ]]\n'
        'if [[ "$MODE" != missing_chain ]]; then echo chain > "$7"; fi\n'
        'if [[ "$MODE" != missing_profile ]]; then echo profile > "$9"; fi\n'
    )
    java.chmod(0o755)
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/release/verify_harmony_candidate.sh"), "sdk.jar", str(package)],
        env={**os.environ, "MODE": mode, "RUNNER_TEMP": str(tmp_path), "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True, text=True,
    )
    assert (result.returncode == 0) == (mode == "verified"), result.stderr
    assert receipt.exists() == (mode == "verified")
    if receipt.exists():
        assert receipt.read_text() == f"{hashlib.sha256(package.read_bytes()).hexdigest()}  candidate.hap\n"
    assert list(tmp_path.glob("xcagi-hap-verify.*")) == []


@pytest.mark.parametrize(
    "mutation",
    [None, "missing_hap", "empty_hap", "missing_checksum", "missing_info", "bad_checksum",
     "bad_digest", "wrong_sha", "dirty_source", "wrong_run", "wrong_signature", "wrong_state"],
)
def test_all_packages_checks_harmony_evidence_before_upload(tmp_path, mutation):
    command = next(
        step["run"] for step in harmony_upload_job()
        if step.get("name") == "Verify HarmonyOS candidate evidence"
    )
    hap = tmp_path / "dist/XCAGI-harmony-unsigned.hap"
    hap.parent.mkdir()
    hap.write_bytes(b"synthetic HAP bytes")
    digest = hashlib.sha256(hap.read_bytes()).hexdigest()
    checksum = hap.with_suffix(".hap.sha256")
    checksum.write_text(f"{digest}  {hap.name}\n")
    info_path = hap.with_suffix(".hap.build-info.json")
    info = {"sha256": digest, "source_commit": "a" * 40, "source_dirty": False,
            "build_run_id": "12345", "state": "candidate", "signature": "unsigned",
            "acceptance": "pending", "target": "ohos-arm64"}
    changes = {"bad_digest": {"sha256": "0" * 64}, "wrong_sha": {"source_commit": "b" * 40},
               "dirty_source": {"source_dirty": True}, "wrong_run": {"build_run_id": "54321"},
               "wrong_signature": {"signature": "signed"}, "wrong_state": {"state": "published"}}
    info.update(changes.get(mutation, {}))
    info_path.write_text(json.dumps(info))
    if mutation == "missing_hap":
        hap.unlink()
    elif mutation == "empty_hap":
        hap.write_bytes(b"")
    elif mutation == "missing_checksum":
        checksum.unlink()
    elif mutation == "missing_info":
        info_path.unlink()
    elif mutation == "bad_checksum":
        checksum.write_text(f"{digest}  another.hap\n")
    result = subprocess.run(
        ["bash", "-e", "-c", command], cwd=tmp_path,
        env={**os.environ, "GITHUB_SHA": "a" * 40, "GITHUB_RUN_ID": "12345"},
        capture_output=True, text=True,
    )
    assert (result.returncode == 0) == (mutation is None), result.stderr
