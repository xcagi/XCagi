"""Exercise full-release planning against real checkout and controller histories."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "xc/scripts/ci/release_full_scope.py"


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.mark.parametrize(
    "case",
    [
        "main",
        "ancestor",
        "unmerged",
        "old_controller",
        "foreign_controller",
        "wrong_checkout",
        "shallow",
        "foreign_repository",
        "nonmain",
        "nonmanual",
        "invalid_sha",
        "missing_main",
    ],
)
def test_full_plan_requires_original_merged_main_checkout(tmp_path, case):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    git(origin, "config", "user.name", "synthetic-release-test")
    git(origin, "config", "user.email", "fixture@example.invalid")
    git(origin, "commit", "--allow-empty", "-qm", "first")
    ancestor = git(origin, "rev-parse", "HEAD")
    git(origin, "commit", "--allow-empty", "-qm", "current main")
    main = git(origin, "rev-parse", "HEAD")
    git(origin, "checkout", "-qb", "unmerged")
    git(origin, "commit", "--allow-empty", "-qm", "candidate")
    unmerged = git(origin, "rev-parse", "HEAD")
    git(origin, "checkout", "-q", "main")
    clone = tmp_path / "checkout"
    depth = ["--depth", "1"] if case == "shallow" else []
    git(tmp_path, "clone", "-q", *depth, origin.as_uri(), str(clone))
    source = ancestor if case == "ancestor" else unmerged if case == "unmerged" else main
    git(clone, "checkout", "-q", "--detach", source)
    if case == "missing_main":
        git(clone, "update-ref", "-d", "refs/remotes/origin/main")
    report = tmp_path / "plan.json"
    output = tmp_path / "github-output"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--source-sha",
            "$(touch injected)"
            if case == "invalid_sha"
            else ancestor
            if case == "wrong_checkout"
            else source,
            "--report",
            str(report),
        ],
        cwd=clone,
        env={
            **os.environ,
            "GITHUB_SHA": ancestor
            if case == "old_controller"
            else unmerged
            if case == "foreign_controller"
            else main,
            "GITHUB_EVENT_NAME": "push" if case == "nonmanual" else "workflow_dispatch",
            "GITHUB_REF": "refs/heads/other" if case == "nonmain" else "refs/heads/main",
            "GITHUB_SERVER_URL": tmp_path.as_uri(),
            "GITHUB_REPOSITORY": "foreign" if case == "foreign_repository" else "origin",
            "GITHUB_OUTPUT": str(output),
        },
        text=True,
        capture_output=True,
        timeout=15,
    )
    accepted = case in {"main", "ancestor"}
    assert (result.returncode == 0) is accepted, result.stderr
    assert report.exists() is accepted
    assert output.exists() is accepted
    assert not (clone / "injected").exists()
    if accepted:
        plan = json.loads(report.read_text())
        assert plan["measurement"] == "full" and plan["source_sha"] == source
        assert plan["backend"] == plan["frontend"] == plan["macos"] == plan["windows"] == "true"
        assert plan["backend_skip"] == plan["frontend_skip"] == "false"
        assert f"source_sha={source}\n" in output.read_text()


def test_published_release_workflow_runs_complete_original_aggregates():
    path = ROOT / ".github/workflows/fhd-ci-cd.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["on"]["workflow_dispatch"]["inputs"]["release_sha"]["required"] == "true"
    assert workflow["env"]["CI_TEST_SCOPE"] == ""
    jobs = workflow["jobs"]
    for name in ("backend-test", "frontend-test"):
        assert jobs[name]["if"] == "always()"
        assert "ssot-drift-gate" in jobs[name]["needs"]
    assert "agent-postgres-transactions" in jobs["backend-test"]["needs"]
    assert jobs["frontend-test-shard"]["steps"]
    backend = "\n".join(step.get("run", "") for step in jobs["backend-test"]["steps"])
    assert "backend_shards.py verify shards" in backend
    assert "check_business_contract_evidence.py" in backend
    assert "backend_shard_aggregate.py" in backend
    assert workflow["defaults"]["run"]["working-directory"] == "xc"
    assert "inputs.push_to_cvm != true" in jobs["docker-build-fhd-api-pr"]["if"]
    assert "inputs.push_to_cvm == true" in jobs["docker-build-fhd-api"]["if"]
    for job in jobs.values():
        for step in job.get("steps", []):
            assert step.get("working-directory") not in {"frontend", "desktop"}
            if step.get("uses", "").startswith("docker/build-push-action@"):
                assert step["with"]["context"] == "xc"
                assert step["with"]["file"] == "./xc/ops/docker/Dockerfile.fhd-api"
            if step.get("uses", "").startswith("actions/download-artifact@"):
                assert step.get("with", {}).get("path") != "dist/deploy"
