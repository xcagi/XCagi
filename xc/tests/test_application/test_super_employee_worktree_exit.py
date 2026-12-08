"""Real Git exit and process ownership for the existing native development entry."""

from __future__ import annotations

import multiprocessing
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from app.application.super_employee.profiles import CODEX_PROFILE
from app.application.super_employee_service import SuperEmployeeService
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_super_employee_canonical import approve
from tests.test_application.test_super_employee_canonical import core as core


def git(*args):
    return subprocess.run(
        ["git", *map(str, args)], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repository(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    repo = tmp_path / "repo"
    git("init", "--bare", tmp_path / "origin.git")
    git("init", repo)
    git("-C", repo, "config", "user.name", "Workspace fixture")
    git("-C", repo, "config", "user.email", "workspace@example.test")
    (repo / ".gitignore").write_text("*.private\n__pycache__/\n")
    git("-C", repo, "add", ".gitignore")
    git("-C", repo, "commit", "-m", "base")
    git("-C", repo, "remote", "add", "origin", tmp_path / "origin.git")
    return repo


def configure(repo, state, persistent=""):
    service = SuperEmployeeService(CODEX_PROFILE, storage_root=state)
    service._cli_path = lambda: "fixture-cli"
    service._cli_workspace = lambda ctx: str(repo)
    service._git_mgr.relay_persistent_worktree_path = lambda: str(persistent)
    return service


def invoke(service, request_id):
    return service._invoke_native(
        user_id=17,
        message="修复当前开发分支",
        context={"request_id": request_id, "mode": "code", "force_cli_direct": True},
        host_only=True,
    )


@pytest.mark.parametrize("artifact", ["late-result.txt", "private-result.private", None])
def test_native_publication_preserves_uncommitted_deliverables(repository, tmp_path, artifact):
    if artifact:
        # A trusted local publication hook creates an extra deliverable after the commit.
        hook = repository / ".git" / "hooks" / "post-commit"
        hook.write_text(f'#!/bin/sh\nprintf "additional result" > "{artifact}"\n')
        hook.chmod(0o755)
    service = configure(repository, tmp_path / "messages")
    paths = []

    def write(cmd, cwd, *timeouts):
        paths.append(Path(cwd))
        (paths[-1] / "feature.py").write_text("answer = 42\n")
        return 0, "已写入变更", "", ""

    service._run_cli_idle = write
    result = invoke(service, "original")
    (wt,) = paths
    if artifact:
        assert (wt / artifact).read_text() == "additional result"
        assert result["workspace_preserved"] and result["reconciliation_required"]
        assert result["published"] and result["verified"] and result["retryable"] is False
        assert result["workspace"] == str(wt)
        assert result["dispatch"]["status"] != "completed"
        branch = result["branch"]
    else:
        receipt = result["assistant_message"]["development_receipt"]
        assert receipt["verified"] and receipt["published"] and not wt.exists()
        branch = receipt["branch"]
    assert (
        git("--git-dir", tmp_path / "origin.git", "show", f"{branch}:feature.py") == "answer = 42"
    )
    invoke(service, "original")
    assert paths == [wt]


def hold_native_workspace(repo, state, wt, ready, release):
    service = configure(repo, state, wt)

    def wait_and_write(cmd, cwd, *timeouts):
        ready.set()
        if not release.wait(30):
            raise RuntimeError("test coordinator timed out")
        (Path(cwd) / "first.txt").write_text("first")
        return 0, "first", "", ""

    service._run_cli_idle = wait_and_write
    invoke(service, "first")


def test_independent_process_cannot_enter_an_active_persistent_workspace(repository, tmp_path):
    wt = tmp_path / "persistent"
    ctx = multiprocessing.get_context("spawn")
    ready, release = ctx.Event(), ctx.Event()
    worker = ctx.Process(
        target=hold_native_workspace, args=(repository, tmp_path / "first", wt, ready, release)
    )
    worker.start()
    try:
        assert ready.wait(30)
        original_branch = git("-C", wt, "branch", "--show-current")
        service = configure(repository, tmp_path / "second", wt)
        calls = []

        def should_not_run(cmd, cwd, *timeouts):
            calls.append(cwd)
            return 0, "unexpected", "", ""

        service._run_cli_idle = should_not_run
        result = invoke(service, "second")
        assert not calls
        assert result["execution_state"] == "not_started"
        assert result["workspace"] == str(wt)
        assert git("-C", wt, "branch", "--show-current") == original_branch
    finally:
        release.set()
        worker.join(30)
        if worker.is_alive():
            worker.terminate()
            worker.join()
    assert worker.exitcode == 0
    assert (wt / "first.txt").read_text() == "first"


def test_nonpersistent_tasks_do_not_share_workspaces(repository, tmp_path):
    both_started = Barrier(2, timeout=15)

    def run(ident):
        service = configure(repository, tmp_path / ("messages-" + ident))
        paths = []

        def write(cmd, cwd, *timeouts):
            paths.append(Path(cwd))
            both_started.wait()
            (paths[0] / "result.txt").write_text(ident)
            return 0, ident, "", ""

        service._run_cli_idle = write
        result = invoke(service, ident)
        return paths[0], result["assistant_message"]["development_receipt"]["branch"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(run, ("A", "B"))
    assert a[0] != b[0] and a[1] != b[1]
    for (wt, branch), ident in ((a, "A"), (b, "B")):
        assert not wt.exists()
        assert git("--git-dir", tmp_path / "origin.git", "show", f"{branch}:result.txt") == ident


@pytest.mark.parametrize("stage", ["unarchived", "locked"])
def test_native_exit_requires_a_reachable_commit_and_a_confirmed_removal(
    repository, tmp_path, stage
):
    hook_name = "pre-push" if stage == "unarchived" else "post-commit"
    hook = repository / ".git" / "hooks" / hook_name
    hook.write_text(
        "#!/bin/sh\n"
        + (
            "git commit --allow-empty -m 'later local result'\n"
            if stage == "unarchived"
            else 'git worktree lock --reason "still in use" "$PWD"\n'
        )
    )
    hook.chmod(0o755)
    service = configure(repository, tmp_path / "messages")

    def write(cmd, cwd, *timeouts):
        (Path(cwd) / "feature.txt").write_text("submitted")
        return 0, "completed coding", "", ""

    service._run_cli_idle = write
    result = invoke(service, "one")
    assert result["published"] and result["workspace_preserved"]
    assert result["retryable"] is False and result["dispatch"]["status"] != "completed"
    assert result["error_code"] == (
        "development_workspace_unarchived"
        if stage == "unarchived"
        else "development_workspace_cleanup_unverified"
    )
    wt = Path(result["workspace"])
    assert wt.is_dir()
    assert (
        git("--git-dir", tmp_path / "origin.git", "show", result["branch"] + ":feature.txt")
        == "submitted"
    )
    if stage == "unarchived":
        assert git("-C", wt, "log", "-1", "--format=%s") == "later local result"


def test_original_approved_sql_run_keeps_the_published_branch_and_unarchived_result(
    core, repository, monkeypatch
):
    hook = repository / ".git" / "hooks" / "post-commit"
    hook.write_text('#!/bin/sh\nprintf "original" > private.private\n')
    hook.chmod(0o755)
    service = core.service
    monkeypatch.setattr(service, "_cli_path", lambda: "fixture-cli")
    monkeypatch.setattr(service, "_cli_workspace", lambda context: str(repository))
    monkeypatch.setattr(service._git_mgr, "relay_persistent_worktree_path", lambda: "")
    paths = []

    def write(cmd, cwd, *timeouts):
        paths.append(Path(cwd))
        (paths[-1] / "feature.txt").write_text("published")
        return 0, "written", "", ""

    monkeypatch.setattr(service, "_run_cli_idle", write)
    options = {**core.context, "device_scope": "local_device", "mode": "code"}
    first = service.invoke(user_id=core.actor.user_id, message="修复当前开发分支", context=options)
    assert first["execution_state"] == "waiting_approval" and not paths
    approve(core, first)
    run = core.repo.get(first["run_id"])
    assert len(run.tool_calls) == 1 and run.steps[0].attempt_count == 1
    result = run.tool_calls[0].output
    assert (
        result["success"] is False
        and result["workspace_preserved"]
        and result["reconciliation_required"]
    )
    receipt = result["external_receipt"]
    assert receipt["published"] and receipt["verified"] and not receipt["retryable"]
    assert receipt["dispatch"]["request_id"] == options["request_id"]
    assert (paths[0] / "private.private").read_text() == "original"
    assert (
        git(
            "--git-dir",
            repository.parent / "origin.git",
            "show",
            receipt["branch"] + ":feature.txt",
        )
        == "published"
    )
    again = service.invoke(user_id=core.actor.user_id, message="修复当前开发分支", context=options)
    assert again["run_id"] == first["run_id"] and len(paths) == 1
