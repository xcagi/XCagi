"""Startup age collection must not bypass task-owned Git cleanup."""

import logging
import os
import shutil
import subprocess
import time

import pytest

from app.application.desktop_relay.cleanup import CleanupPorts, WorkspaceCollector


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def _collector(root):
    return WorkspaceCollector(
        CleanupPorts(lambda: root, lambda: 3600, time.time, shutil.rmtree),
        logging.getLogger(__name__),
    )


def _expire(path):
    old = time.time() - 7200
    os.utime(path, (old, old))


@pytest.mark.parametrize("state", ["tracked", "untracked", "ignored", "detached", "clean"])
def test_startup_gc_preserves_task_worktree(tmp_path, state):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "Relay")
    _git(repo, "config", "user.email", "relay@example.test")
    (repo / "tracked.txt").write_text("base", encoding="utf-8")
    (repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")
    wt = tmp_path / "xcagi-wt-task"
    _git(repo, "worktree", "add", "--detach", str(wt), "HEAD")
    payload = wt / ("tracked.txt" if state in {"tracked", "detached", "clean"} else f"{state}.txt")
    if state != "clean":
        payload.write_text("task result", encoding="utf-8")
    if state == "detached":
        _git(wt, "add", "tracked.txt")
        _git(wt, "commit", "-m", "local result")
    before = payload.read_bytes(), _git(wt, "rev-parse", "HEAD")
    _expire(wt)
    collector = _collector(tmp_path)
    assert collector.collect() == collector.collect() == 0
    assert (payload.read_bytes(), _git(wt, "rev-parse", "HEAD")) == before


def test_startup_gc_preserves_unverified_worktree_but_cleans_scratch(tmp_path):
    pending = tmp_path / "xcagi-wt-unverified"
    pending.mkdir()
    (pending / "result.txt").write_text("pending", encoding="utf-8")
    scratch = tmp_path / "xcmax_product_scratch" / "old"
    scratch.mkdir(parents=True)
    fresh = scratch.parent / "fresh"
    fresh.mkdir()
    _expire(pending)
    _expire(scratch)
    assert _collector(tmp_path).collect() == 1
    assert (pending / "result.txt").read_text(encoding="utf-8") == "pending"
    assert not scratch.exists()
    assert fresh.exists()
