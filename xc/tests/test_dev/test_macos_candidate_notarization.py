"""Candidate signing must reach both notarization gates before publishing receipts."""

import base64
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
KEY = "APP_STORE_CONNECT_API_PRIVATE_KEY_BASE64"
KEY_ID = "APP_STORE_CONNECT_API_KEY_ID"
ISSUER = "APP_STORE_CONNECT_API_ISSUER_ID"


@pytest.mark.parametrize("arch", ["arm64", "x64"])
def test_candidate_passes_the_release_credentials_to_both_gates(arch, tmp_path):
    workflow = yaml.safe_load(
        (ROOT.parent / ".github/workflows/build-all-packages.yml").read_text()
    )
    release = yaml.safe_load((ROOT / ".github/workflows/release-desktop.yml").read_text())
    jobs = workflow["jobs"]
    steps = jobs[f"desktop-macos-{arch}"]["steps"]
    build = next(step for step in steps if step.get("name") == "Build signed macOS installer")
    dmg = next(step for step in steps if step.get("name") == "Notarize and staple DMG")
    reference = next(
        job["env"]
        for job in release["jobs"].values()
        if any(
            step.get("name") == "Build macOS enterprise installer" for step in job.get("steps", [])
        )
    )
    for key in (KEY_ID, ISSUER, KEY):
        assert (
            build["env"][key] == dmg["env"][key] == reference[key] == "${{ secrets." + key + " }}"
        )
    assert [step for step in steps if KEY in step.get("env", {})] == [build, dmg]
    assert "build-installer.sh" in build["run"] and "finalize-macos-dmg.sh" in dmg["run"]
    receipt = next(
        step for step in steps if step.get("name") == "Record the finalized macOS candidate"
    )
    upload = next(
        step for step in steps if step.get("with", {}).get("name") == f"xcagi-desktop-macos-{arch}"
    )
    assert steps.index(build) < steps.index(dmg) < steps.index(receipt) < steps.index(upload)
    assert upload["if"] == "github.event.repository.private == true"
    assert not build.get("continue-on-error") and not dmg.get("continue-on-error")
    # Missing configuration must fail before starting security, npm or a package build.
    for missing in (KEY_ID, ISSUER, KEY):
        env = {name: "synthetic" for name in (KEY_ID, ISSUER, KEY) if name != missing}
        run = subprocess.run(
            [shutil.which("bash"), "-c", build["run"]],
            cwd=tmp_path,
            env={**env, "PATH": ""},
            capture_output=True,
            text=True,
        )
        assert run.returncode and missing in run.stderr, run.stderr


def test_installer_preparation_does_not_inherit_the_apple_private_key(tmp_path):
    git = tmp_path / "git"
    observed = tmp_path / "presence"
    git.write_text(
        "#!/bin/sh\n"
        'printf "%s" "${APP_STORE_CONNECT_API_PRIVATE_KEY_BASE64+present}" > "$OBSERVED"\n'
        "exit 43\n"
    )
    git.chmod(0o700)
    # Stop at the first repository check, before downloads, signing or filesystem changes.
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/package/build-installer.sh")],
        cwd=tmp_path,
        env={
            "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
            "HOME": str(tmp_path),
            "OBSERVED": str(observed),
            KEY: "synthetic-private-key",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 43, result.stderr
    assert observed.read_text() == ""


@pytest.mark.parametrize("outcome", ["accepted", "rejected", "missing"])
def test_app_hook_uses_private_ephemeral_key_and_propagates_result(tmp_path, outcome):
    hook = tmp_path / "notarize.cjs"
    shutil.copyfile(ROOT / "desktop/build/notarize.cjs", hook)
    client = tmp_path / "node_modules/@electron/notarize"
    client.mkdir(parents=True)
    (client / "package.json").write_text('{"type":"module","exports":"./index.js"}')
    (client / "index.js").write_text("""
import assert from 'node:assert/strict'
import fs from 'node:fs'
export async function notarize(options) {
  assert.equal(options.appleApiKeyId, 'FIXTURE')
  assert.equal(options.appleApiIssuer, 'synthetic-issuer')
  assert.equal(options.appPath, '/synthetic/Fixture.app')
  assert.equal(fs.statSync(options.appleApiKey).mode & 0o777, 0o600)
  assert.equal(fs.readFileSync(options.appleApiKey, 'utf8'), 'synthetic-only')
  fs.writeFileSync(process.env.VISITED, options.appleApiKey)
  if (process.env.OUTCOME === 'rejected') throw Error('synthetic provider rejection')
}
""")
    visited = tmp_path / "visited"
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "CI": "1",
        "OUTCOME": outcome,
        "VISITED": str(visited),
        KEY_ID: "FIXTURE",
        ISSUER: "synthetic-issuer",
    }
    if outcome != "missing":
        env[KEY] = base64.b64encode(b"synthetic-only").decode()
    run = subprocess.run(
        [
            "node",
            "-e",
            "require('./notarize.cjs').default({electronPlatformName:'darwin',"
            "appOutDir:'/synthetic',packager:{appInfo:{productFilename:'Fixture'}}})",
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert (run.returncode == 0) == (outcome == "accepted"), run.stderr
    assert visited.exists() == (outcome != "missing")
    if visited.exists():
        assert not Path(visited.read_text()).exists()
    assert not list(tmp_path.rglob("*.p8"))
    assert "synthetic-only" not in run.stdout + run.stderr
    if outcome == "missing":
        assert "CI build requires Apple notarization" in run.stderr
    if outcome == "rejected":
        assert "synthetic provider rejection" in run.stderr
