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
    assert guard["steps"][-1]["env"]["REQUESTED_SOURCE_SHA"] == "${{ inputs.source_sha }}"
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


def test_same_version_on_another_commit_cannot_replace_nightly_source(tmp_path):
    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
            cwd=tmp_path, text=True,
        ).strip()

    git("init", "-q")
    (tmp_path / "VERSION.md").write_bytes((ROOT / "VERSION.md").read_bytes())
    git("add", "VERSION.md")
    git("commit", "-qm", "verified nightly source")
    pushed = git("rev-parse", "HEAD")
    (tmp_path / "unrelated.txt").write_text("another change on main")
    git("add", "unrelated.txt")
    git("commit", "-qm", "unrelated same-version change")
    later = git("rev-parse", "HEAD")
    assert git("diff", pushed, later, "--", "VERSION.md") == ""
    # Exercise the real source version helper with the unchanged project anchors.
    (tmp_path / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
    step = jobs()["candidate-version"]["steps"][-1]
    for requested, accepted in ((pushed, False), (later[:7], False), (later, True), ("", True)):
        output = tmp_path / f"output-{requested}"
        checked = subprocess.run(
            ["bash", "-c", step["run"]], cwd=tmp_path, capture_output=True, text=True,
            env={**os.environ, "GITHUB_OUTPUT": str(output), "GITHUB_SHA": later,
                 "REQUESTED_SOURCE_SHA": requested, "REQUESTED_VERSION": canonical_version()},
        )
        assert (checked.returncode == 0) == accepted, checked.stdout + checked.stderr
        if accepted:
            assert output.read_text() == f"version={canonical_version()}\n"
        else:
            assert "Requested source SHA" in checked.stdout
            assert not output.exists()


def test_static_build_dependency_install_does_not_download_node_gpu_providers():
    packaging = jobs()
    engineering = yaml.safe_load(
        (ROOT.parent / ".github/workflows/engineering-checks.yml").read_text()
    )["jobs"]
    for job, command in [
        (packaging["frontend"], "bash scripts/package/build-frontend.sh"),
        (packaging["admin-console"], "npm ci --prefix frontend"),
        (engineering["web-builds"], "npm ci --no-audit --no-fund"),
    ]:
        install = next(step for step in job["steps"] if step.get("run") == command)
        assert install["env"]["ONNXRUNTIME_NODE_INSTALL"] == "skip"
