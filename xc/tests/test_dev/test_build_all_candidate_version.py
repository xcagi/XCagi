"""All candidate builders must use the version verified for the selected checkout."""

import os
import subprocess
from pathlib import Path

import pytest
import yaml

from scripts.dev.verify_version_anchors import canonical_version


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT.parent / ".github/workflows/build-all-packages.yml"


def jobs():
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]


@pytest.mark.parametrize("form", ["default", "canonical", "prefix", "different", "prefix-only"])
def test_candidate_version_matches_checkout(tmp_path, form):
    step = jobs()["candidate-version"]["steps"][-1]
    version = canonical_version()
    inputs = {"default": "", "canonical": version, "prefix": f"v{version}",
              "different": f"{version}.1", "prefix-only": "V"}
    output = tmp_path / "output"
    git_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    result = subprocess.run(
        ["bash", "-c", step["run"]], cwd=ROOT, capture_output=True, text=True,
        env={**os.environ, "REQUESTED_VERSION": inputs[form], "GITHUB_OUTPUT": str(output),
             "GITHUB_SHA": git_sha},
    )
    if form in {"different", "prefix-only"}:
        assert result.returncode != 0
        assert "Requested version does not match" in result.stdout
        assert not output.exists()
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert output.read_text() == f"version={version}\n"


def test_all_platforms_wait_for_the_same_verified_source_version():
    workflow_jobs = jobs()
    guard = workflow_jobs["candidate-version"]
    assert guard["outputs"]["version"] == "${{ steps.candidate.outputs.version }}"
    assert guard["steps"][-1]["env"]["REQUESTED_VERSION"] == "${{ inputs.version }}"
    for name, job in workflow_jobs.items():
        if name == "candidate-version":
            continue
        dependencies = job["needs"]
        if isinstance(dependencies, str):
            dependencies = [dependencies]
        assert "candidate-version" in dependencies, name
        commands = "\n".join(step.get("run", "") for step in job["steps"])
        assert "inputs.version" not in commands
        if name.startswith("desktop-"):
            assert "needs.candidate-version.outputs.version" in commands
