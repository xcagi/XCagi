"""Exercise the daily candidate on isolated real Git worktrees."""

import json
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
    rows = json.loads((project / "config/download_release.json").read_text())["release_history"]
    assert len(rows) == 1 and rows[0]["provenance"]["integrated_main"] == head
    nightly.prepare("2026-12-08", head)
    assert git(root, "diff", "--binary") == changes
    assert len(git(root, "worktree", "list").splitlines()) == 1


@pytest.mark.parametrize("failure", ["missing_heading", "late_gate", "wrong_source", "stale_main", "overlap"])
def test_daily_candidate_leaves_original_bytes_on_failure(checkout, failure):
    root, project = checkout
    if failure == "missing_heading":
        (project / "CHANGELOG.md").write_text("Historical release notes only\n")
    elif failure == "late_gate":
        (project / "scripts/dev/ssot_cli.py").write_text("raise SystemExit(3)\n")
    if failure in {"missing_heading", "late_gate", "stale_main"}:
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
