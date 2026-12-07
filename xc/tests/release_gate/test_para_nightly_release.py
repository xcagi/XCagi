import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from scripts.dev import push_preflight
from scripts.release import para_nightly_release as release

SOURCE = "a" * 40
REVIEWED = "b" * 40
MERGE = "c" * 40
CHECK_TIME = datetime(2026, 11, 20, 22, tzinfo=UTC)


def ready_fixtures():
    data = {
        "git/ref/heads/main": {"object": {"sha": SOURCE}},
        "pulls/41": {
            "number": 41,
            "merged": True,
            "head": {"sha": REVIEWED},
            "base": {"ref": "main", "repo": {"full_name": "xcagi/XCagi"}},
            "merge_commit_sha": MERGE,
            "merged_at": "2026-11-20T18:15:00Z",
            "created_at": "2026-11-19T17:00:00Z",
        },
        f"compare/{MERGE}...{SOURCE}": {"status": "ahead"},
    }
    data["pulls?state=all&sort=created&direction=desc&per_page=100&page=1"] = [data["pulls/41"]]
    return data


def test_queue_id_comes_from_approved_window_receipts():
    data = ready_fixtures()
    first = release.completed_batch({41: REVIEWED}, CHECK_TIME, data.__getitem__)
    data["git/ref/heads/main"]["object"]["sha"] = MERGE
    data[f"compare/{MERGE}...{MERGE}"] = {"status": "identical"}
    repeated = release.completed_batch({41: REVIEWED}, CHECK_TIME, data.__getitem__)
    assert first["source"] == SOURCE
    assert first["branch"].startswith("automation/para-release-2026-11-21-")
    assert repeated["branch"] == first["branch"]


@pytest.mark.parametrize("repository", ["42433422/XCMAX", "foreign/XCMAX"])
def test_other_repositories_do_not_contribute_a_merge_receipt(repository):
    data = ready_fixtures()
    data["pulls/41"]["base"]["repo"]["full_name"] = repository
    assert release.completed_batch({41: REVIEWED}, CHECK_TIME, data.__getitem__) == {
        "reason": "missing_exact_merge_receipt",
        "pr": 41,
    }


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("merged", False, "missing_exact_merge_receipt"),
        ("merged_at", None, "missing_exact_merge_receipt"),
        ("head", {"sha": "d" * 40}, "missing_exact_merge_receipt"),
        ("merged_at", "2026-11-19T18:15:00Z", "no_new_merge_in_current_window"),
        ("merged_at", "2026-11-20T21:00:00Z", "no_new_merge_in_current_window"),
    ],
)
def test_unready_batch_cannot_create_a_version(key, value, expected):
    data = ready_fixtures()
    data["pulls/41"][key] = value
    result = release.completed_batch({41: REVIEWED}, CHECK_TIME, data.__getitem__)
    assert result["reason"] == expected
    assert "source" not in result


def test_github_clock_and_read_only_diagnostic():
    workflow = yaml.load(
        (release.FHD / ".github/workflows/para-nightly-release.yml").read_text(encoding="utf-8"),
        Loader=yaml.BaseLoader,
    )
    assert workflow["on"]["schedule"] == [{"cron": "0 22 * * *"}]
    assert workflow["jobs"]["verify-integration"]["if"] == (
        "github.ref == 'refs/heads/main' && github.repository == 'xcagi/XCagi'"
    )
    assert "github.event_name == 'schedule'" in workflow["jobs"]["prepare-version"]["if"]
    proposal = workflow["jobs"]["prepare-version"]["steps"][-1]["run"]
    assert proposal.index("git commit") < proposal.index("push_preflight.py --fix")
    assert proposal.index("push_preflight.py --fix") < proposal.index("git push")
    assert "--label hold-merge" in proposal
    assert "gh pr merge" not in proposal
    assert "XCMAX_MAIN_MERGE_QUEUE" in proposal
    assert "build-private-candidates" not in workflow["jobs"]


@pytest.mark.parametrize("state", ["open", "closed"])
def test_unapproved_pr_does_not_veto_the_approved_release_batch(state):
    data = ready_fixtures()
    data["pulls?state=all&sort=created&direction=desc&per_page=100&page=1"].insert(
        0, {**data["pulls/41"], "number": 42, "merged_at": None, "state": state}
    )
    assert release.completed_batch({41: REVIEWED}, CHECK_TIME, data.__getitem__)["source"] == SOURCE


def test_empty_approved_queue_never_promotes_inventory_to_release_authorization():
    assert release.completed_batch({}, CHECK_TIME, ready_fixtures().__getitem__) == {
        "reason": "empty_integration_queue"
    }


@pytest.fixture
def nightly_checkout(tmp_path, monkeypatch):
    origin, checkout = tmp_path / "origin", tmp_path / "checkout"
    origin.mkdir()

    def git(cwd, *args):
        return subprocess.check_output(["git", "-C", str(cwd), *args], text=True).strip()

    git(origin, "init", "--initial-branch=main")
    git(origin, "config", "user.name", "Nightly regression")
    git(origin, "config", "user.email", "nightly@example.invalid")
    scripts = origin / "xc/scripts/dev"
    scripts.mkdir(parents=True)
    for name in ("check_net_deletion.py", "verify_version_anchors.py"):
        shutil.copyfile(release.FHD / "scripts/dev" / name, scripts / name)
    (origin / "xc/metrics").mkdir()
    (origin / "xc/CHANGELOG.md").write_text("# Changes\n\n## Unreleased\n\n")
    (origin / "xc/VERSION.md").write_text("**XCAGI 稳定产品版本**：`1.0.0.1`\n")
    git(origin, "add", ".")
    subprocess.run(
        [sys.executable, str(scripts / "check_net_deletion.py"), "--update"],
        check=True,
        capture_output=True,
    )
    git(origin, "add", ".")
    git(origin, "commit", "-m", "initial main")
    source = git(origin, "rev-parse", "HEAD")
    checkout.mkdir()
    git(checkout, "init", "--initial-branch=main")
    git(checkout, "remote", "add", "origin", origin.as_uri())
    git(checkout, "fetch", "--depth=1", "origin", source)
    git(checkout, "checkout", "--detach", "FETCH_HEAD")
    git(checkout, "config", "user.name", "Nightly regression")
    git(checkout, "config", "user.email", "nightly@example.invalid")
    assert git(checkout, "rev-parse", "--is-shallow-repository") == "true"
    assert not git(checkout, "for-each-ref", "refs/remotes/origin/main")
    monkeypatch.setattr(push_preflight, "REPO_ROOT", checkout)
    monkeypatch.setattr(push_preflight, "FHD_ROOT", checkout / "xc")
    steps = yaml.load(
        (release.FHD / ".github/workflows/para-nightly-release.yml").read_text(),
        Loader=yaml.BaseLoader,
    )["jobs"]["prepare-version"]["steps"]

    def candidate(version):
        source = git(checkout, "rev-parse", "HEAD")
        (checkout / "xc/VERSION.md").write_text(f"**XCAGI 稳定产品版本**：`{version}`\n")
        with (checkout / "xc/CHANGELOG.md").open("a") as stream:
            stream.write(f"- Candidate {version}.\n")
        env = {
            **os.environ,
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}",
            "SOURCE": source,
            "GITHUB_OUTPUT": str(tmp_path / "output"),
        }
        baseline = steps[-2]["run"].split(
            "python scripts/dev/ssot_cli.py check version product-lines\n", 1
        )[1]
        subprocess.run(
            ["bash", "-euo", "pipefail", "-c", baseline],
            cwd=checkout / "xc",
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        git(checkout, "add", "-u")
        git(checkout, "commit", "-m", f"candidate {version}")
        git(checkout, "merge-base", "--is-ancestor", source, "HEAD")
        return source, json.loads((checkout / "xc/metrics/line_baseline.json").read_text())

    return candidate, steps[-1], tmp_path, checkout


def test_proposal_preflight_works_in_exact_shallow_checkout_without_origin_main(
    nightly_checkout,
):
    candidate, proposal, _, _ = nightly_checkout
    source, _ = candidate("1.0.0.2")
    commands = re.findall(r"scripts/dev/push_preflight\.py ([^;)]+)", proposal["run"])
    assert len(commands) == 2  # Retry loop and final publication guard must use the same base.
    for command in commands:
        assert push_preflight.main(shlex.split(command.replace("$SOURCE", source))) == 0


def test_consecutive_baseline_increases_record_the_batch_reason_in_the_proposal(
    nightly_checkout,
):
    candidate, proposal, tmp_path, checkout = nightly_checkout
    rounds = []
    for version in ("1.0.0.2", "1.0.0.3"):
        source, baseline = candidate(version)
        ok, detail = push_preflight.check_net_deletion(source)
        assert ok, detail
        rounds.append((version, source, baseline))
    assert rounds[1][2]["lines"] > rounds[0][2]["lines"]
    assert rounds[1][2]["note"] != rounds[0][2]["note"]
    assert proposal["env"]["BASELINE_REASON"] == "${{ steps.version.outputs.baseline_reason }}"
    body_command = next(
        line
        for line in proposal["run"].splitlines()
        if '> "$RUNNER_TEMP/para-release-pr.md"' in line
    )
    for version, source, baseline in rounds:
        reason = baseline["note"]
        assert version in reason and source in reason
        assert f"baseline_reason={reason}\n" in (tmp_path / "output").read_text()
        subprocess.run(
            ["bash", "-euo", "pipefail", "-c", body_command],
            check=True,
            cwd=checkout,
            env={
                **os.environ,
                "SOURCE": source,
                "head": "d" * 40,
                "BASELINE_REASON": reason,
                "RUNNER_TEMP": str(tmp_path),
            },
        )
        assert reason in (tmp_path / "para-release-pr.md").read_text()


@pytest.fixture
def candidate_checkout(tmp_path, monkeypatch):
    """Exercise the generator with real release inputs, a local Git HEAD and no publication."""
    from scripts.dev import verify_version_anchors as anchors
    from scripts.dev import version_sync

    product = tmp_path / "xc"
    paths = {name for name, _, _ in anchors.ANCHORS}
    paths.update(
        (
            ".github/workflows/release-desktop.yml",
            ".github/workflows/release-desktop-mac-ota.yml",
            "CHANGELOG.md",
            "desktop/resources/build-info.json",
        )
    )
    for name in list(paths):
        if name.endswith(".dart"):
            parts = re.findall(r"part\s+'([^']+)'\s*;", (release.FHD / name).read_text())
            paths.update(str(Path(name).parent / part) for part in parts)
    for name in paths:
        target = product / name
        target.parent.mkdir(exist_ok=True, parents=True)
        shutil.copyfile(release.FHD / name, target)
    # Successful allocation cases start without an outstanding nightly reservation.
    # Preserve the real schema and version projections but isolate the mutable ledger.
    catalog_file = product / "config/download_release.json"
    catalog = json.loads(catalog_file.read_bytes())
    catalog["release_history"] = [
        {"version": "0.0.0.0", "date": "2025-01-01", "publication_state": "withdrawn",
         "publication_scope": "para-nightly", "notes": ["prior candidate"]}
    ]
    catalog_file.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + "\n")
    (product / "CHANGELOG.md").write_text(
        "## Unreleased\n- Existing entry.\n\n## Unreleased\n- Historical note.\n"
    )
    git = ["git", "-C", str(tmp_path)]
    subprocess.run([*git, "init", "--initial-branch=main"], check=True, capture_output=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [
            *git,
            "-c",
            "user.name=Candidate",
            "-c",
            "user.email=ci@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    subprocess.run(
        [*git, "remote", "add", "origin", "https://github.com/xcagi/XCagi.git"], check=True
    )
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    monkeypatch.setattr(anchors, "REPO_ROOT", product)
    monkeypatch.setattr(version_sync, "REPO_ROOT", product)
    monkeypatch.setattr(release, "FHD", product)
    monkeypatch.setattr(release, "CATALOG", product / "config/download_release.json")
    return product, git, head


@pytest.mark.parametrize("repository", ["xcagi/XCagi", "xcagi/XCMAX"])
def test_candidate_uses_checked_out_repository_and_preserves_history(
    candidate_checkout, repository
):
    from scripts.dev import verify_version_anchors as anchors

    product, git, head = candidate_checkout
    subprocess.run(
        [*git, "remote", "set-url", "origin", f"git@github.com:{repository}.git"], check=True
    )
    mirror = product.parent / "成都修茈科技有限公司/xc/config/release_train.json"
    mirror.parent.mkdir(parents=True)
    mirror.write_bytes(b"untouched")
    if repository == "xcagi/XCMAX":
        with pytest.raises(ValueError, match="unknown candidate source repository"):
            release.prepare_candidate(head, "2026-12-05")
        assert mirror.read_bytes() == b"untouched"
        return
    before = json.loads(release.CATALOG.read_bytes())
    build_info = (product / "desktop/resources/build-info.json").read_bytes()
    prior = anchors.canonical_version()
    expected = release.next_daily_version(prior)
    assert release.prepare_candidate(head, "2026-12-05") == expected
    assert anchors.verify() == []
    after = json.loads(release.CATALOG.read_bytes())
    assert after["release_ready"] is False
    row, *history = after["release_history"]
    assert row["version"] == expected
    assert row["publication_state"] == "candidate"
    assert row["provenance"] == {"repository": repository, "integrated_main": head}
    assert history == before["release_history"]
    assert after["android_version"] == before["android_version"]
    assert after["android_git_sha"] == before["android_git_sha"]
    assert (product / "desktop/resources/build-info.json").read_bytes() == build_info
    changelog = (product / "CHANGELOG.md").read_text()
    assert changelog == (
        f"## Unreleased\n- Para 集成批次候选版本 {expected}。\n- Existing entry.\n"
        "\n## Unreleased\n- Historical note.\n"
    )
    for name in ("release-desktop", "release-desktop-mac-ota"):
        workflow = yaml.load(
            (product / f".github/workflows/{name}.yml").read_text(), Loader=yaml.BaseLoader
        )
        version_choice = workflow["on"]["workflow_dispatch"]["inputs"]["version"]
        assert version_choice["default"] == expected
        assert version_choice["options"][:2] == [expected, prior]
    assert mirror.read_bytes() == b"untouched"
    with pytest.raises(ValueError, match="awaiting completion"):
        release.prepare_candidate(head, "2026-12-05")


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        ("1.0.0.8", "1.0.0.9"),
        ("1.0.0.9", "1.0.1.0"),
        ("1.0.9.9", "1.1.0.0"),
        ("1.9.9.9", "2.0.0.0"),
        ("9.9.9.9", "10.0.0.0"),
    ],
)
def test_daily_version_decimal_carry(current, expected):
    assert release.next_daily_version(current) == expected


@pytest.mark.parametrize("current", ["1.0.0.10", "1.00.0.1", "01.0.0.1", "1.0.0", "1.0.0.-1"])
def test_daily_version_rejects_noncanonical_sequence(current):
    with pytest.raises(ValueError, match="canonical four-part"):
        release.next_daily_version(current)


@pytest.mark.parametrize("state", ["accepted", "published", "withdrawn"])
def test_same_day_cannot_allocate_again_after_candidate_finishes(candidate_checkout, state):
    product, _, head = candidate_checkout
    day = "2026-12-05"
    release.prepare_candidate(head, day)
    catalog = json.loads(release.CATALOG.read_bytes())
    catalog["release_history"][0]["publication_state"] = state
    release.CATALOG.write_text(json.dumps(catalog), encoding="utf-8")
    paths = (product / "VERSION.md", product / "CHANGELOG.md", release.CATALOG)
    before = {path: path.read_bytes() for path in paths}
    with pytest.raises(ValueError, match="already allocated"):
        release.prepare_candidate(head, day)
    assert all(path.read_bytes() == raw for path, raw in before.items())


def test_failed_candidate_is_retryable_and_does_not_invent_provenance(
    candidate_checkout, monkeypatch
):
    from scripts.dev import version_sync

    product, git, head = candidate_checkout
    with pytest.raises(ValueError, match="verified main checkout"):
        release.prepare_candidate("0" * 40, "2026-12-05")
    with monkeypatch.context() as config:
        config.setenv("GITHUB_REPOSITORY", "foreign/XCagi")
        with pytest.raises(ValueError, match="differs from the candidate checkout"):
            release.prepare_candidate(head, "2026-12-05")

    original_replace = version_sync.replace_file_bytes

    def fail_sync(path, data):
        if path == product / "pyproject.toml":
            raise OSError("simulated projection write failure")
        return original_replace(path, data)

    with monkeypatch.context() as config:
        config.setattr(version_sync, "replace_file_bytes", fail_sync)
        with pytest.raises(RuntimeError, match="version anchors did not synchronize"):
            release.prepare_candidate(head, "2026-12-05")
    assert subprocess.check_output([*git, "status", "--porcelain"], text=True) == ""
    assert (
        release.prepare_candidate(head, "2026-12-05")
        == json.loads(release.CATALOG.read_bytes())["release_history"][0]["version"]
    )


@pytest.mark.parametrize(
    "options",
    ['["2.0.0.4", "2.0.0.2"]', '\n          - "2.0.0.4" # previous\n          - "2.0.0.2"'],
)
@pytest.mark.parametrize("current", ["2.0.0.4", "2.0.0.5"])
def test_candidate_keeps_previous_dispatch_choices_and_other_gates(options, current):
    workflow = f"""on:
  workflow_dispatch:
    inputs:
      version:
        type: choice
        default: "2.0.0.4"
        options: {options}
      unrelated:
        default: "2.0.0.4"
jobs:
  release:
    if: github.ref_protected
"""
    result = release._candidate_workflow(workflow, current, "2.0.0.6")
    before = yaml.load(workflow, Loader=yaml.BaseLoader)
    after = yaml.load(result, Loader=yaml.BaseLoader)
    expected = ["2.0.0.6"] + (["2.0.0.5"] if current == "2.0.0.5" else []) + ["2.0.0.4", "2.0.0.2"]
    choice = before["on"]["workflow_dispatch"]["inputs"]["version"]
    choice.update(default="2.0.0.6", options=expected)
    assert before == after
    assert result[result.index("      unrelated:") :] == workflow[workflow.index("      unrelated:") :]
    if "# previous" in workflow:
        assert '- "2.0.0.4" # previous' in result
    with pytest.raises(ValueError, match="future"):
        release._candidate_workflow(workflow, "2.0.0.3", "2.0.0.4")


def test_candidate_rejects_malformed_version_choices_without_changing_checkout(candidate_checkout):
    product, _, head = candidate_checkout
    workflow = product / ".github/workflows/release-desktop.yml"
    workflow.write_text(workflow.read_text().replace("type: choice", "type: string", 1))
    before = {path: path.read_bytes() for path in (workflow, product / "VERSION.md", release.CATALOG)}
    with pytest.raises(ValueError, match="version choice input"):
        release.prepare_candidate(head, "2026-12-05")
    assert all(path.read_bytes() == raw for path, raw in before.items())


def test_candidate_rejects_shared_yaml_values():
    workflow = """shared: &shared "2.0.0.4"
on:
  workflow_dispatch:
    inputs:
      version:
        type: choice
        default: *shared
        options: ["2.0.0.4"]
"""
    with pytest.raises(ValueError, match="independent YAML values"):
        release._candidate_workflow(workflow, "2.0.0.4", "2.0.0.5")
