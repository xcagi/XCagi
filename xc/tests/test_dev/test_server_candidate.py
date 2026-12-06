import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.dev.verify_version_anchors import canonical_version

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = "scripts/package/build-server-candidate.sh"


def test_server_reuses_same_run_frontend_and_only_publishes_raw_archive_privately():
    workflow = yaml.safe_load(
        (ROOT.parent / ".github/workflows/build-all-packages.yml").read_text()
    )
    job = workflow["jobs"]["server"]
    assert set(job["needs"]) == {"candidate-version", "frontend"}
    assert workflow["permissions"] == {"contents": "read"}
    checkout, frontend, build, receipt, package = job["steps"]
    assert checkout["with"]["persist-credentials"] is False
    assert frontend["with"] == {"name": "xcagi-vue-dist", "path": "xc/templates/vue-dist"}
    assert build["env"] == {"PRODUCT_VERSION": "${{ needs.candidate-version.outputs.version }}"}
    assert build["run"] == "bash " + SCRIPT
    assert receipt["with"]["path"] == "${{ runner.temp }}/xcagi-server-receipt/"
    assert package["with"]["path"] == "${{ runner.temp }}/xcagi-server-package/"
    assert package["if"] == "github.event.repository.private == true"
    assert all(step["with"]["if-no-files-found"] == "error" for step in (receipt, package))


@pytest.fixture
def candidate(tmp_path):
    for path in (
        SCRIPT,
        "scripts/deploy/lib/version.sh",
        "scripts/dev/verify_version_anchors.py",
        "VERSION.md",
    ):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, target)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "."], cwd=tmp_path, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "commit",
            "-qm",
            "Synthetic source",
        ],
        cwd=tmp_path,
        check=True,
    )
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=tmp_path, text=True).strip()
    index = tmp_path / "templates/vue-dist/index.html"
    index.parent.mkdir(parents=True)
    index.write_text("shared frontend")
    binary = tmp_path / "docker"
    # This fixture exercises failure handling. A real production build runs in the candidate workflow.
    binary.write_text("""#!/bin/bash
set -eu
echo "$1 $2" >> "$OBSERVED"
case "$1 $2" in
  'buildx build') [[ " $* " == *" --target production --load "* ]] ;;
  'image inspect')
    case "$4" in
      *Architecture*) echo linux/amd64 ;;
      *revision*) echo "$GITHUB_SHA" ;;
      *version*) echo "$PRODUCT_VERSION" ;;
      *) echo 'sha256:fixture' ;;
    esac ;;
  'image save') echo 'synthetic archive' ;;
  'image rm') ;;
  'image load') [[ "$(gzip -dc "$4")" == 'synthetic archive' ]] ;;
  'run --rm')
    [[ " $* " == *" --network none "* ]]
    if [[ " $* " == *" --entrypoint sha256sum "* ]]; then echo "$INDEX_SHA  /app/templates/vue-dist/index.html"; fi
    if [[ " $* " == *" --entrypoint gunicorn "* && "$MODE" == "bad-server" ]]; then exit 42; fi ;;
  *) exit 93 ;;
esac
""")
    binary.chmod(0o700)
    env = {
        **os.environ,
        "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
        "GITHUB_SHA": sha,
        "PRODUCT_VERSION": canonical_version(),
        "GITHUB_RUN_ID": "3",
        "GITHUB_RUN_ATTEMPT": "2",
        "RUNNER_TEMP": str(tmp_path),
        "MODE": "ok",
        "OBSERVED": str(tmp_path / "docker-calls"),
        "INDEX_SHA": hashlib.sha256(index.read_bytes()).hexdigest(),
    }
    return tmp_path, env


@pytest.mark.parametrize(
    "fault",
    ["wrong-source", "wrong-version", "missing-frontend", "wrong-frontend", "bad-server", "none"],
)
def test_server_receipt_requires_a_reloaded_image_and_matching_source(candidate, fault):
    root, env = candidate
    if fault == "wrong-source":
        env["GITHUB_SHA"] = "0" * 40
    elif fault == "wrong-version":
        env["PRODUCT_VERSION"] += ".1"
    elif fault == "missing-frontend":
        (root / "templates/vue-dist/index.html").unlink()
    elif fault == "wrong-frontend":
        env["INDEX_SHA"] = "0" * 64
    elif fault == "bad-server":
        env["MODE"] = fault
    proc = subprocess.run(["bash", SCRIPT], cwd=root, env=env, capture_output=True, text=True)
    receipt = root / "xcagi-server-receipt/build-info.json"
    assert (proc.returncode == 0) == (fault == "none"), proc.stderr
    if fault != "none":
        assert not receipt.exists()
        assert not (receipt.parent / "SHA256SUMS").exists()
        if fault in {"wrong-source", "wrong-version", "missing-frontend"}:
            assert not (root / "docker-calls").exists()
        return
    data = json.loads(receipt.read_text())
    archive = root / "xcagi-server-package" / data["filename"]
    assert data["source_sha"] == env["GITHUB_SHA"] and data["version"] == env["PRODUCT_VERSION"]
    assert (
        data["frontend_index_sha256"] == env["INDEX_SHA"] and data["size"] == archive.stat().st_size
    )
    assert sorted(path.name for path in receipt.parent.iterdir()) == [
        "SHA256SUMS",
        "build-info.json",
    ]
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert (receipt.parent / "SHA256SUMS").read_text().split() == [digest, data["filename"]]
