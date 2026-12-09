from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/dev/mod_publish_plan.py"
SPEC = importlib.util.spec_from_file_location("mod_publish_plan", SCRIPT)
assert SPEC and SPEC.loader
plan = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(plan)


def git(root, *args):
    return plan.run(root, "git", *args)


def commit_main(root, message):
    git(root, "add", "xc")
    git(root, "commit", "-qm", message)
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    return git(root, "rev-parse", "HEAD")


def write_mod(root, source, version="1.0.0"):
    directory = root / source
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "manifest.json").write_text(json.dumps({"id": directory.name, "version": version}))
    (directory / "backend").mkdir(exist_ok=True)
    (directory / "backend/worker.py").write_text("original\n")


@pytest.fixture
def repository(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Mod publication test")
    git(tmp_path, "config", "user.email", "fixture@example.invalid")
    for source in (
        "xc/mods/_employees/employee-one",
        "xc/mods_admin/_employees/admin-one",
        "xc/mods/host-one",
        "xc/XCAGI/mods/industry-one",
        "xc/mods/bridge/xcagi-customer-service-bridge",
    ):
        write_mod(tmp_path, source)
    git(tmp_path, "add", "xc")
    git(tmp_path, "commit", "-qm", "baseline")
    return tmp_path


@pytest.mark.parametrize(
    "path,expected",
    [
        ("xc/mods/_employees/worker/backend/nested/task.py", "xc/mods/_employees/worker"),
        ("xc/mods/host-one/frontend/pages/index.vue", "xc/mods/host-one"),
        ("xc/mods/foundation/docs/frontend/index.js", "xc/mods/foundation/docs"),
        ("xc/mods/system/crm/backend/task.py", "xc/mods/system/crm"),
        ("xc/mods/custom/customer-one/manifest.json", "xc/mods/custom/customer-one"),
        ("xc/mods_admin/_employees/worker/backend/task.py", "xc/mods_admin/_employees/worker"),
        ("xc/mods_admin/_employees/manifest.json", None),
        (
            "xc/mods/bridge/xcagi-lan-license-bridge/backend/routes.py",
            "xc/mods/bridge/xcagi-lan-license-bridge",
        ),
        ("xc/XCAGI/mods/industry-one/backend/routes.py", "xc/XCAGI/mods/industry-one"),
        ("xc/mods/_employees/manifest.json", None),
        ("xc/mods/../../secrets/file", None),
        ("unrelated/xc/mods/test/source", None),
    ],
)
def test_changed_path_uses_package_root_not_parent_of_leaf(path, expected):
    assert plan.source_root(path) == expected


def test_exact_main_ancestor_and_all_source_roots(repository):
    for source in (
        "xc/mods/_employees/employee-one",
        "xc/mods_admin/_employees/admin-one",
        "xc/mods/host-one",
        "xc/XCAGI/mods/industry-one",
    ):
        write_mod(repository, source, "1.0.1")
    canonical = "xc/mods/bridge/xcagi-customer-service-bridge"
    write_mod(repository, canonical, "1.0.0.1")
    sha = commit_main(repository, "versioned fixes")
    git(repository, "commit", "--allow-empty", "-qm", "unrelated metrics")
    git(repository, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repository, "checkout", "--detach", sha)
    rows = plan.discover(repository, sha)
    by_id = {row["id"]: row for row in rows}
    expected_ids = "employee-one admin-one host-one industry-one xcagi-customer-service-bridge"
    assert by_id.keys() == set(expected_ids.split())
    assert {row["version"] for row in rows} == {"1.0.1", "1.0.0.1"}
    bridge = by_id["xcagi-customer-service-bridge"]
    assert (bridge["source"], bridge["version"]) == (canonical, "1.0.0.1")
    with pytest.raises(ValueError, match="HEAD"):
        plan.discover(repository, "a" * 40)


def test_branch_only_source_rejected(repository):
    git(repository, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repository, "commit", "--allow-empty", "-qm", "unmerged private branch")
    with pytest.raises(subprocess.CalledProcessError):
        plan.discover(repository, git(repository, "rev-parse", "HEAD"))


def test_changed_mirror_cannot_publish_over_stale_canonical(repository):
    source = "xc/XCAGI/mods/host-one"
    write_mod(repository, source)
    commit_main(repository, "baseline mirror")
    (repository / source / "backend/worker.py").write_text("fixed source\n")
    with pytest.raises(ValueError, match="strictly higher manifest.version"):
        plan.discover(repository, commit_main(repository, "source changed without version bump"))

    write_mod(repository, source, "1.0.1")
    with pytest.raises(ValueError, match="canonical source disagree"):
        plan.discover(repository, commit_main(repository, "mirror only fix"))


def test_required_checks_use_exact_sha_latest_attempt_and_expected_app():
    sha = "a" * 40
    protection = {"checks": [{"context": "test", "app_id": 1}]}
    good = {
        "id": 10,
        "name": "test",
        "head_sha": sha,
        "app": {"id": 1},
        "status": "completed",
        "conclusion": "success",
    }
    plan.verify_required_checks(protection, [{"check_runs": [good]}], [], sha)
    for bad in (
        {**good, "head_sha": "b" * 40},
        {**good, "app": {"id": 2}},
        {**good, "id": 11, "conclusion": "failure"},
        {**good, "id": 11, "status": "in_progress"},
    ):
        rows = [good, bad] if bad["id"] == 11 else [bad]
        with pytest.raises(ValueError, match="not successful"):
            plan.verify_required_checks(protection, [{"check_runs": rows}], [], sha)
    with pytest.raises(ValueError, match="no readable"):
        plan.verify_required_checks({}, [], [], sha)


def test_workflow_binds_main_source_and_does_not_cancel_other_mods(tmp_path):
    root = SCRIPT.parents[3]
    assert not (root / "xc/.github/workflows/mod-auto-publish.yml").exists()
    text = (root / ".github/workflows/fhd-mod-auto-publish.yml").read_text()
    workflow = yaml.safe_load(text)
    event = workflow.get("on", workflow.get(True))
    assert "pull_request" not in event
    assert event["push"]["branches"] == ["main"]
    assert set(event["push"]["paths"]) == {
        "xc/mods/**",
        "xc/mods_admin/**",
        "xc/XCAGI/mods/**",
        "xc/config/duty_roster.json",
    }
    assert event["workflow_dispatch"]["inputs"]["source_sha"]["required"]
    assert "cancel-in-progress: true" not in text
    for job in workflow["jobs"].values():
        checkout = next(row for row in job["steps"] if row.get("uses") == "actions/checkout@v4")
        assert checkout["with"]["ref"] == "${{ env.SOURCE_SHA }}"
    assert '--src "$MOD_SOURCE"' in text
    assert "--wait-seconds 1800 --public-only" in text
    candidate = next(row for row in workflow["jobs"]["prepare"]["steps"] if row.get("id") == "candidate")
    assert candidate["if"] == "github.event_name == 'push'"
    assert "secrets." not in json.dumps(candidate)
    assert '--base-sha "$BEFORE_SHA" --public-only --plan-only' in candidate["run"]
    assert candidate["env"]["BEFORE_SHA"] == "${{ github.event.before }}"
    assert event["workflow_dispatch"]["inputs"]["publish_release"]["default"] is False
    steps = workflow["jobs"]["package-and-publish"]["steps"]
    guard = next(
        row for row in steps if row.get("name") == "Require signing configuration before building"
    )
    failed = subprocess.run(
        ["bash", "-c", guard["run"]],
        cwd=tmp_path,
        env={},
        capture_output=True,
        text=True,
        check=False,
    )
    assert failed.returncode != 0
    assert "refusing unsigned publication" in failed.stdout
    assert list(tmp_path.iterdir()) == []
    assert '--sign --private-key "$key_path"' in text
    assert "build-runtime-mod-frontend.mjs" in text


@pytest.mark.parametrize("kind", ["rename_only", "unversioned_edit", "versioned_edit"])
def test_management_relocation_preserves_release_version_gate(repository, kind):
    old = "xc/mods/_employees/employee-one"
    new = "xc/mods_admin/_employees/employee-one"
    (repository / new).parent.mkdir(parents=True, exist_ok=True)
    git(repository, "mv", old, new)
    if kind != "rename_only":
        (repository / new / "backend/worker.py").write_text("actual repair\n")
    if kind == "versioned_edit":
        (repository / new / "manifest.json").write_text(
            json.dumps({"id": "employee-one", "version": "1.0.1"})
        )
    sha = commit_main(repository, "relocate management source")
    if kind == "unversioned_edit":
        with pytest.raises(ValueError, match="strictly higher manifest.version"):
            plan.discover(repository, sha)
    elif kind == "rename_only":
        assert plan.discover(repository, sha) == []
        assert plan.discover(repository, sha, "employee-one") == []
    else:
        assert plan.discover(repository, sha) == [
            {"id": "employee-one", "source": new, "version": "1.0.1"}
        ]


def test_public_source_plan_covers_entire_push_without_authorizing_publication(repository):
    before = git(repository, "rev-parse", "HEAD")
    roster = repository / "xc/config/duty_roster.json"
    roster.parent.mkdir(parents=True, exist_ok=True)
    roster.write_text(json.dumps({"areas": [{"ids": ["duty-one"]}], "retired_employee_ids": ["retired-one"]}))

    def add(source, **fields):
        write_mod(repository, source)
        manifest = repository / source / "manifest.json"
        content = json.loads(manifest.read_text())
        content.update(public_listing=True, **fields)
        manifest.write_text(json.dumps(content))

    add("xc/mods/employees/Retired-One", artifact="employee_pack")
    add("xc/mods/foundation/public-mod")
    add("xc/mods/custom/customer-path", customer_id="test-customer")
    add("xc/mods/_employees/duty-one", artifact="employee_pack")
    add("xc/mods/tools/customer-one", customer_id="test-customer")
    add("xc/mods_admin/_employees/internal-one", artifact="employee_pack")
    add("xc/XCAGI/mods/mirror-one")
    commit_main(repository, "first push commit")
    add("xc/mods/_employees/public-employee", artifact="employee_pack")
    add("xc/mods/tools/private-one", visibility="private")
    write_mod(repository, "xc/mods/tools/no-explicit-consent")
    sha = commit_main(repository, "last push commit")
    output = repository / "plan.json"
    args = [sys.executable, str(SCRIPT), "--source-sha", sha, "--repository", "test/repo", "--public-only", "--output", str(output)]
    run = subprocess.run(args + ["--base-sha", before, "--plan-only"], cwd=repository, capture_output=True, text=True, check=True)
    result = json.loads(output.read_text())
    assert result["plan_only"] is True
    assert result["source_sha"] == sha
    assert {row["id"] for row in result["include"]} == {"public-mod", "public-employee"}
    assert json.loads(run.stdout)["include"] == result["include"]
    output.unlink()
    for forbidden in ("customer-path", "Retired-One", "duty-one", "customer-one", "internal-one", "mirror-one", "private-one", "no-explicit-consent"):
        result = subprocess.run(args + ["--mod-id", forbidden, "--plan-only"], cwd=repository, capture_output=True, text=True)
        assert result.returncode != 0
        assert "no eligible public canonical release" in result.stderr
        assert not output.exists()


@pytest.mark.parametrize("mode", ["manual", "push"])
@pytest.mark.parametrize(
    "canonical,public,allowed",
    [
        ("xc/mods/_employees/paired", False, False),
        ("xc/mods_admin/_employees/paired", True, False),
        ("xc/mods/paired", True, True),
    ],
)
def test_public_mirror_cannot_override_canonical_eligibility(
    repository, mode, canonical, public, allowed
):
    mirror = "xc/mods/tools/paired"
    roster = repository / "xc/config/duty_roster.json"
    roster.parent.mkdir(parents=True, exist_ok=True)
    roster.write_text("{}")

    def write(source, version, listing):
        write_mod(repository, source, version)
        path = repository / source / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest["public_listing"] = listing
        path.write_text(json.dumps(manifest))

    write(canonical, "1.0.0", public)
    write(mirror, "1.0.0", True)
    before = commit_main(repository, "canonical and mirror")
    if mode == "push":
        write(canonical, "1.0.1", public)
        write(mirror, "1.0.1", True)
        sha = commit_main(repository, "update both sources")
        extra = ["--base-sha", before]
    else:
        git(repository, "commit", "--allow-empty", "-qm", "unrelated")
        git(repository, "update-ref", "refs/remotes/origin/main", "HEAD")
        sha = git(repository, "rev-parse", "HEAD")
        extra = ["--mod-id", "paired"]
    output = repository / "plan.json"
    result = subprocess.run(
        [
            sys.executable, str(SCRIPT), "--source-sha", sha,
            "--repository", "test/repo", "--public-only", "--plan-only",
            "--output", str(output), *extra,
        ],
        cwd=repository, capture_output=True, text=True,
    )
    if allowed:
        assert result.returncode == 0, result.stderr
        assert json.loads(output.read_text())["include"] == [{
            "id": "paired", "source": canonical,
            "version": "1.0.1" if mode == "push" else "1.0.0",
        }]
    else:
        assert result.returncode != 0
        assert "canonical source is not eligible for publication" in result.stderr
        assert not output.exists()
