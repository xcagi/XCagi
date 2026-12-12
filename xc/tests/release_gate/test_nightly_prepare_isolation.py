"""Exercise the daily candidate on isolated real Git worktrees."""

import json
import shutil
import subprocess

import pytest

from scripts.release import nightly_prepare as nightly


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path / "source"
    project = root / "xc"
    scripts = project / "scripts/dev"
    scripts.mkdir(parents=True)
    (project / "config").mkdir()
    site = "成都修茈科技有限公司"
    (root / site / "scripts").mkdir(parents=True)
    shutil.copyfile(nightly.XC.parent / site / "scripts/build_public_site.py",
                    root / site / "scripts/build_public_site.py")
    for relative in ("config/saas_plans.json", "config/public_cases.json",
                     "scripts/dev/verify_version_anchors.py"):
        shutil.copyfile(nightly.XC / relative, project / relative)
    (root / site / "site/data").mkdir(parents=True)
    (root / site / "site/data/public-site.json").write_text('{"product":{"version":"1.0.0.9"}}\n')
    manifest = project / "mobile-flutter-poc/ohos/AppScope/app.json5"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps({"app": {"versionName": "1.0.0.9", "versionCode": 100011}}))
    (project / "config/download_release.json").write_text('{"release_history": [], "release_ready": true}\n')
    (project / "VERSION.md").write_text("| **XCAGI 稳定产品版本** | `1.0.0.9` |\n")
    (project / "CHANGELOG.md").write_text("## Unreleased\n")
    (project / "projection.txt").write_text("before\n")
    (scripts / "version_sync.py").write_text("from pathlib import Path\nPath('projection.txt').write_text('after\\n')\n")
    for name in ("product_lines_status.py", "ssot_cli.py"):
        (scripts / name).write_text("pass\n")
    git(root, "init", "--initial-branch=main", "--quiet")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    git(root, "add", ".")
    git(root, "commit", "-qm", "release fixture")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(nightly, "XC", project)
    monkeypatch.setattr(nightly, "canonical_version", lambda: "1.0.0.9")
    return root, project


def test_daily_candidate_applies_verified_projection_once(checkout):
    root, project = checkout
    head = git(root, "rev-parse", "HEAD")
    nightly.prepare("2026-12-08", head)
    changes = git(root, "diff", "--binary")
    assert "1.0.1.0" in (project / "VERSION.md").read_text()
    assert (project / "projection.txt").read_text() == "after\n"
    summary = root / "成都修茈科技有限公司/site/data/public-site.json"
    assert json.loads(summary.read_bytes())["product"]["version"] == "1.0.1.0"
    manifest = project / "mobile-flutter-poc/ohos/AppScope/app.json5"
    assert json.loads(manifest.read_bytes())["app"]["versionCode"] == 100012
    rows = json.loads((project / "config/download_release.json").read_text())["release_history"]
    assert len(rows) == 1 and rows[0]["provenance"]["integrated_main"] == head
    nightly.prepare("2026-12-08", head)
    assert git(root, "diff", "--binary") == changes
    assert json.loads(manifest.read_bytes())["app"]["versionCode"] == 100012
    assert len(git(root, "worktree", "list").splitlines()) == 1


@pytest.mark.parametrize("name,code", [("1.0.0.9", True), ("1.0.0.9", 0),
                                       ("1.0.0.9", 2**31 - 1), ("1.0.0.8", 100011)])
def test_bad_harmony_identity_preserves_entire_checkout(checkout, name, code):
    root, project = checkout
    manifest = project / "mobile-flutter-poc/ohos/AppScope/app.json5"
    manifest.write_text(json.dumps({"app": {"versionName": name, "versionCode": code}}))
    git(root, "add", ".")
    git(root, "commit", "-qm", "invalid Harmony identity")
    head = git(root, "rev-parse", "HEAD")
    git(root, "update-ref", "refs/remotes/origin/main", head)
    with pytest.raises(ValueError, match="HarmonyOS"):
        nightly.prepare("2026-12-08", head)
    assert git(root, "status", "--porcelain") == ""


@pytest.mark.parametrize("failure", ["missing_heading", "late_gate", "invalid_site_data", "wrong_source", "stale_main", "overlap"])
def test_daily_candidate_leaves_original_bytes_on_failure(checkout, failure):
    root, project = checkout
    if failure == "missing_heading":
        (project / "CHANGELOG.md").write_text("Historical release notes only\n")
    elif failure == "late_gate":
        (project / "scripts/dev/ssot_cli.py").write_text("raise SystemExit(3)\n")
    elif failure == "invalid_site_data":
        (project / "config/public_cases.json").write_text("{}")
    if failure in {"missing_heading", "late_gate", "invalid_site_data", "stale_main"}:
        git(root, "add", ".")
        git(root, "commit", "--allow-empty", "-qm", "fixture variant")
        if failure != "stale_main":
            git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    if failure == "overlap":
        (project / "projection.txt").write_text("preserve my local change\n")
    head = git(root, "rev-parse", "HEAD")
    original = git(root, "diff", "--binary")
    expected = ValueError if failure in {"missing_heading", "wrong_source", "stale_main"} else subprocess.CalledProcessError
    with pytest.raises(expected):
        nightly.prepare("2026-12-08", "0" * 40 if failure == "wrong_source" else head)
    assert git(root, "diff", "--binary") == original
    assert git(root, "diff", "--cached") == ""
    assert len(git(root, "worktree", "list").splitlines()) == 1


@pytest.mark.parametrize(("subsequent", "skipped"), [
    ("unchanged", True), ("empty-commit", True), ("daily-log", True), ("reverted", True),
    ("source", False), ("other-doc", False), ("non-date-report", False),
])
def test_next_day_uses_actual_changes_since_committed_candidate(checkout, monkeypatch, capsys,
                                                               subsequent, skipped):
    root, project = checkout
    head = git(root, "rev-parse", "HEAD")
    nightly.prepare("2026-12-08", head)
    # The ordinary version synchronizer updates the platform display version.
    manifest = project / "mobile-flutter-poc/ohos/AppScope/app.json5"
    data = json.loads(manifest.read_bytes())
    data["app"]["versionName"] = "1.0.1.0"
    manifest.write_text(json.dumps(data))
    git(root, "add", ".")
    git(root, "commit", "-qm", "first candidate")
    if subsequent in {"daily-log", "other-doc", "non-date-report", "source", "reverted"}:
        name = {"daily-log": "docs/changelog/2026-12-08.md", "other-doc": "docs/manual.md",
                "non-date-report": "docs/changelog/template.md"}.get(subsequent, "source.py")
        changed = project / name
        changed.parent.mkdir(parents=True, exist_ok=True)
        changed.write_text("changed input\n")
        git(root, "add", ".")
        git(root, "commit", "-qm", "later change")
        if subsequent == "reverted":
            git(root, "revert", "--no-edit", "HEAD")
    elif subsequent == "empty-commit":
        git(root, "commit", "--allow-empty", "-qm", "empty change")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(nightly, "canonical_version", lambda: "1.0.1.0")
    nightly.prepare("2026-12-09", git(root, "rev-parse", "HEAD"))
    result = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert result["skipped"] is skipped
    assert result["version"] == ("1.0.1.0" if skipped else "1.0.1.1")
    assert (git(root, "status", "--porcelain") == "") is skipped
    assert json.loads(manifest.read_bytes())["app"]["versionCode"] == (100012 if skipped else 100013)


@pytest.mark.parametrize("damage", ["missing-provenance", "ambiguous", "absent-source"])
def test_unverifiable_previous_daily_candidate_never_reserves_another_number(checkout, monkeypatch, damage):
    root, project = checkout
    nightly.prepare("2026-12-08", git(root, "rev-parse", "HEAD"))
    catalog = project / "config/download_release.json"
    data = json.loads(catalog.read_bytes())
    row = data["release_history"][0]
    if damage == "missing-provenance":
        del row["provenance"]
    elif damage == "ambiguous":
        data["release_history"].append(dict(row))
    else:
        row["provenance"]["integrated_main"] = "f" * 40
    catalog.write_text(json.dumps(data))
    git(root, "add", ".")
    git(root, "commit", "-qm", "invalid prior candidate")
    git(root, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.setattr(nightly, "canonical_version", lambda: "1.0.1.0")
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        nightly.prepare("2026-12-09", git(root, "rev-parse", "HEAD"))
    assert git(root, "status", "--porcelain") == ""
