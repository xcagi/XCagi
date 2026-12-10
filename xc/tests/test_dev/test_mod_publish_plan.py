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


@pytest.mark.parametrize("filename", ["中文.txt", "line\nbreak.txt", "tab\tname.txt"])
def test_changed_quoted_paths_require_version_bump(repository, filename):
    source = "xc/mods/host-one"
    path = repository / source / "backend" / filename
    path.write_text("original\n")
    git(repository, "config", "core.quotePath", "true")
    before = commit_main(repository, "tracked unusual filename")
    path.write_text("changed\n")
    sha = commit_main(repository, "change unusual filename without version")
    with pytest.raises(ValueError, match="strictly higher manifest.version"):
        plan.discover(repository, sha, base_sha=before)
    with pytest.raises(ValueError, match="strictly higher manifest.version"):
        plan.discover(repository, sha, "host-one")
    write_mod(repository, source, "1.0.1")
    sha = commit_main(repository, "versioned unusual filename update")
    assert plan.discover(repository, sha, base_sha=before) == [
        {"id": "host-one", "source": source, "version": "1.0.1"}
    ]



@pytest.mark.parametrize("mod_id", ["", "host-one"])
def test_cross_package_rename_requires_source_version_bump(repository, mod_id):
    source = "xc/mods/host-one"
    destination = "xc/mods/host-two"
    write_mod(repository, destination)
    git(repository, "config", "diff.renames", "true")
    before = commit_main(repository, "two packages")
    git(
        repository, "mv", f"{source}/backend/worker.py",
        f"{destination}/backend/moved.py",
    )
    (repository / destination / "manifest.json").write_text(
        json.dumps({"id": "host-two", "version": "1.0.1"})
    )
    sha = commit_main(repository, "move file and bump only destination")
    with pytest.raises(ValueError, match="host-one: source changed"):
        plan.discover(repository, sha, mod_id, base_sha=before)

    (repository / source / "manifest.json").write_text(
        json.dumps({"id": "host-one", "version": "1.0.1"})
    )
    sha = commit_main(repository, "bump source too")
    rows = plan.discover(repository, sha, mod_id, base_sha=before)
    assert {row["id"]: row["version"] for row in rows} == (
        {"host-one": "1.0.1"} if mod_id else {"host-one": "1.0.1", "host-two": "1.0.1"}
    )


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


@pytest.mark.parametrize(
    "kind",
    ["dirty_manifest", "staged_manifest", "dirty_backend", "dirty_roster", "staged_roster", "untracked"],
)
def test_discover_rejects_source_changes_outside_exact_commit(repository, kind):
    roster = repository / "xc/config/duty_roster.json"
    roster.parent.mkdir(parents=True, exist_ok=True)
    roster.write_text("{}")
    sha = commit_main(repository, "tracked roster")
    source = repository / "xc/mods/host-one"
    if kind in {"dirty_manifest", "staged_manifest"}:
        path = source / "manifest.json"
        path.write_text(json.dumps({"id": "host-one", "version": "1.0.1", "public_listing": True}))
    elif kind == "dirty_backend":
        path = source / "backend/worker.py"
        path.write_text("unreviewed source\n")
    elif kind in {"dirty_roster", "staged_roster"}:
        path = roster
        path.write_text('{"retired_employee_ids":["host-one"]}')
    else:
        write_mod(repository, "xc/mods/tools/untracked")
    if kind.startswith("staged"):
        git(repository, "add", str(path.relative_to(repository)))
    with pytest.raises(ValueError, match="differs from source_sha"):
        plan.discover(repository, sha, "host-one")


def test_discover_ignores_untracked_manifest_even_when_gitignored(repository):
    git(repository, "commit", "--allow-empty", "-qm", "unrelated")
    sha = git(repository, "rev-parse", "HEAD")
    git(repository, "update-ref", "refs/remotes/origin/main", sha)
    (repository / ".git/info/exclude").write_text("xc/mods/tools/ignored/\n")
    write_mod(repository, "xc/mods/tools/ignored")
    with pytest.raises(ValueError, match="no source manifest"):
        plan.discover(repository, sha, "ignored")
    (repository / "unrelated.txt").write_text("unrelated")
    assert plan.discover(repository, sha, "host-one") == [
        {"id": "host-one", "source": "xc/mods/host-one", "version": "1.0.0"}
    ]


@pytest.mark.parametrize(
    "relative,blocked",
    [
        ("backend/injected.local.py", True),
        ("backend/中文 空格.local.py", True),
        ("__pycache__/worker.pyc", False),
        (".env.local", False),
        ("META-INF/signature.json", False),
    ],
)
def test_discover_rejects_ignored_files_that_would_enter_package(repository, relative, blocked):
    source = "xc/mods/host-one"
    git(repository, "commit", "--allow-empty", "-qm", "unrelated")
    sha = git(repository, "rev-parse", "HEAD")
    git(repository, "update-ref", "refs/remotes/origin/main", sha)
    (repository / ".git/info/exclude").write_text(
        "*.local.py\n__pycache__/\n.env*\nMETA-INF/\n"
    )
    target = repository / source / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("ignored payload\n")
    assert not git(repository, "status", "--porcelain=v1", "--", source)
    if blocked:
        with pytest.raises(ValueError, match="ignored file would enter publication package"):
            plan.discover(repository, sha, "host-one")
    else:
        assert plan.discover(repository, sha, "host-one") == [
            {"id": "host-one", "source": source, "version": "1.0.0"}
        ]


@pytest.mark.parametrize("kind", ["dirty", "staged", "untracked"])
def test_public_source_filter_requires_exact_tracked_roster(repository, kind):
    roster = repository / "xc/config/duty_roster.json"
    roster.parent.mkdir(parents=True, exist_ok=True)
    roster.write_text("{}")
    if kind != "untracked":
        commit_main(repository, "tracked roster")
        roster.write_text('{"retired_employee_ids":["host-one"]}')
        if kind == "staged":
            git(repository, "add", str(roster.relative_to(repository)))
    with pytest.raises(subprocess.CalledProcessError):
        plan.public_source_filter(repository)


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
    candidate = next(
        row for row in workflow["jobs"]["prepare"]["steps"] if row.get("id") == "candidate"
    )
    assert candidate["if"] == "github.event_name == 'push'"
    assert "secrets." not in json.dumps(candidate)
    assert '--base-sha "$BEFORE_SHA" --public-only --plan-only' in candidate["run"]
    assert candidate["env"]["BEFORE_SHA"] == "${{ github.event.before }}"
    assert event["workflow_dispatch"]["inputs"]["publish_release"]["default"] is False
    inventory_step = next(
        row
        for row in workflow["jobs"]["prepare"]["steps"]
        if row.get("name") == "Reconcile existing public sources without publication credentials"
    )
    assert (
        inventory_step["if"]
        == "github.event_name == 'workflow_dispatch' && inputs.publish_release == false"
    )
    assert "secrets." not in json.dumps(inventory_step)
    assert "--public-only --plan-only" in inventory_step["run"]
    assert "--inventory-only --catalog-base" in inventory_step["run"]
    release_step = next(
        row for row in workflow["jobs"]["prepare"]["steps"] if row.get("id") == "plan"
    )
    assert (
        release_step["if"] == "github.event_name == 'workflow_dispatch' && inputs.publish_release"
    )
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
    roster.write_text(
        json.dumps({"areas": [{"ids": ["duty-one"]}], "retired_employee_ids": ["retired-one"]})
    )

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
    args = [
        sys.executable,
        str(SCRIPT),
        "--source-sha",
        sha,
        "--repository",
        "test/repo",
        "--public-only",
        "--output",
        str(output),
    ]
    run = subprocess.run(
        args + ["--base-sha", before, "--plan-only"],
        cwd=repository,
        capture_output=True,
        text=True,
        check=True,
    )
    result = json.loads(output.read_text())
    assert result["plan_only"] is True
    assert result["source_sha"] == sha
    assert {row["id"] for row in result["include"]} == {"public-mod", "public-employee"}
    assert json.loads(run.stdout)["include"] == result["include"]
    output.unlink()
    for forbidden in (
        "customer-path",
        "Retired-One",
        "duty-one",
        "customer-one",
        "internal-one",
        "mirror-one",
        "private-one",
        "no-explicit-consent",
    ):
        result = subprocess.run(
            args + ["--mod-id", forbidden, "--plan-only"],
            cwd=repository,
            capture_output=True,
            text=True,
        )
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
            sys.executable,
            str(SCRIPT),
            "--source-sha",
            sha,
            "--repository",
            "test/repo",
            "--public-only",
            "--plan-only",
            "--output",
            str(output),
            *extra,
        ],
        cwd=repository,
        capture_output=True,
        text=True,
    )
    if allowed:
        assert result.returncode == 0, result.stderr
        assert json.loads(output.read_text())["include"] == [
            {
                "id": "paired",
                "source": canonical,
                "version": "1.0.1" if mode == "push" else "1.0.0",
            }
        ]
    else:
        assert result.returncode != 0
        assert "canonical source is not eligible for publication" in result.stderr
        assert not output.exists()


def test_inventory_reads_unchanged_canonical_sources_only(repository):
    roster = repository / "xc/config/duty_roster.json"
    roster.parent.mkdir(parents=True, exist_ok=True)
    roster.write_text("{}")

    def add(source, **fields):
        write_mod(repository, source)
        path = repository / source / "manifest.json"
        manifest = json.loads(path.read_text())
        manifest.update(fields)
        path.write_text(json.dumps(manifest))

    add("xc/mods/system/public-crm", public_listing=True)
    add("xc/mods/employees/public-worker", public_listing=True, artifact="employee_pack")
    add("xc/mods/custom/private-customer", public_listing=True, tenant_id="customer")
    add("xc/mods/_employees/hidden-mirror", public_listing=False)
    add("xc/mods/tools/hidden-mirror", public_listing=True)
    add("xc/mods_admin/_employees/internal", public_listing=True)
    add("xc/mods/tools/internal", public_listing=True)
    commit_main(repository, "existing official sources")
    git(repository, "commit", "--allow-empty", "-qm", "unrelated")
    git(repository, "update-ref", "refs/remotes/origin/main", "HEAD")
    sha = git(repository, "rev-parse", "HEAD")
    assert plan.discover(repository, sha) == []
    rows = plan.public_inventory(repository, sha)
    assert [(row["id"], row["artifact"]) for row in rows] == [
        ("public-crm", "mod"),
        ("public-worker", "employee_pack"),
    ]


def _catalog_row(pkg, item_id, version="1.0.0", category="mod_asset"):
    return {
        "pkg_id": pkg,
        "id": item_id,
        "version": version,
        "material_category": category,
        "product_type": "module" if category == "mod_asset" else "employee",
        "compliance_status": "approved",
    }


def test_inventory_reconciles_short_pages_and_real_empty_category():
    from urllib.parse import parse_qs, urlsplit

    source = [
        {"id": pkg, "artifact": artifact, "source": f"xc/mods/{pkg}", "version": "1.0.0"}
        for pkg, artifact in (
            ("crm", "mod"),
            ("wms", "mod"),
            ("missing", "mod"),
            ("employee", "employee_pack"),
        )
    ]
    offsets = []

    def read(url):
        params = parse_qs(urlsplit(url).query)
        category, offset = params["material_category"][0], int(params["offset"][0])
        offsets.append((category, offset))
        if category == "ai_employee":
            return {"total": 0, "items": []}
        return {
            "total": 2,
            "items": [[_catalog_row("crm", 1), _catalog_row("wms", 2, "0.9.0")][offset]],
        }

    report = plan.reconcile_public_inventory(source, "https://example.invalid", read)
    assert report["complete"] is True
    assert report["categories"]["ai_employee"] == {"state": "read", "count": 0}
    assert offsets == [("mod_asset", 0), ("mod_asset", 1), ("ai_employee", 0)]
    assert {row["id"]: row["status"] for row in report["inventory"]} == {
        "crm": "listed_exact",
        "wms": "different_version",
        "missing": "not_visible",
        "employee": "not_visible",
    }


@pytest.mark.parametrize(
    "bad",
    [
        {"ok": False, "total": 0, "items": []},
        *({"ok": value, "total": 0, "items": []} for value in ("false", "true", 0, 1, None, [], {})),
        [],
        None,
        {"total": 1, "items": []},
        {"total": 0},
        {"total": True, "items": []},
        {"total": 2, "items": [_catalog_row("crm", 1), _catalog_row("crm", 2)]},
        {"total": 1, "items": [_catalog_row("crm", 1, category="ai_employee")]},
    ],
)
def test_inventory_invalid_category_never_reports_missing(bad):
    from scripts.dev.publish_modstore import PublishError

    sources = [{"id": "crm", "artifact": "mod", "source": "xc/mods/crm", "version": "1.0.0"}]

    def read(url):
        if "material_category=mod_asset" in url:
            return bad
        raise PublishError("simulated 502")

    report = plan.reconcile_public_inventory(sources, "https://example.invalid", read)
    assert report["complete"] is False
    assert report["categories"]["mod_asset"] == {"state": "unknown"}
    assert report["inventory"][0]["status"] == "unknown"


@pytest.mark.parametrize("artifact,expected_category", [
    ("mod", "mod_asset"), ("employee_pack", "ai_employee"),
])
@pytest.mark.parametrize("category", ["mod_asset", "ai_employee"])
@pytest.mark.parametrize("version", ["1.0.0", "0.9.0"])
@pytest.mark.parametrize("partial", [False, True])
def test_inventory_checks_product_category_in_both_directions(
    artifact, expected_category, category, version, partial
):
    from urllib.parse import parse_qs, urlsplit

    from scripts.dev.publish_modstore import PublishError

    def read(url):
        current = parse_qs(urlsplit(url).query)["material_category"][0]
        if current != category:
            if partial:
                raise PublishError("unavailable")
            return {"total": 0, "items": []}
        return {"total": 1, "items": [_catalog_row("audit", 3, version, category)]}

    source = [{"id": "audit", "artifact": artifact, "source": "xc/mods/audit", "version": "1.0.0"}]
    report = plan.reconcile_public_inventory(source, "https://example.invalid", read)
    if category != expected_category:
        expected = "category_mismatch"
    elif version != "1.0.0":
        expected = "different_version"
    else:
        expected = "observed_exact" if partial else "listed_exact"
    assert report["complete"] is (not partial)
    assert report["inventory"][0]["status"] == expected


def test_inventory_cross_category_duplicate_is_unknown():
    def read(url):
        category = "ai_employee" if "material_category=ai_employee" in url else "mod_asset"
        return {"total": 1, "items": [_catalog_row("crm", 1, category=category)]}

    source = [{"id": "crm", "artifact": "mod", "source": "xc/mods/crm", "version": "1.0.0"}]
    report = plan.reconcile_public_inventory(source, "https://example.invalid", read)
    assert report["complete"] is False
    assert report["inventory"][0]["status"] == "unknown"


def test_inventory_only_cannot_enter_release_plan(repository):
    git(repository, "update-ref", "refs/remotes/origin/main", "HEAD")
    sha = git(repository, "rev-parse", "HEAD")
    output = repository / "inventory.json"
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--source-sha",
            sha,
            "--repository",
            "test/repo",
            "--inventory-only",
            "--public-only",
            "--catalog-base",
            "https://example.invalid",
            "--output",
            str(output),
        ],
        cwd=repository,
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "inventory-only requires" in result.stderr
    assert not output.exists()
