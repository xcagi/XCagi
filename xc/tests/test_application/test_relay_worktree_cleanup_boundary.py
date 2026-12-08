"""Changes between the relay's archive check and Git's final removal check."""

import subprocess

import pytest

from app.domain.app_pure.git_workspace_manager import GitWorkspaceManager


def test_late_untracked_file_survives_when_repository_hides_untracked_files(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    remote = tmp_path / "origin.git"
    worktree = tmp_path / "relay worktree"
    repo.mkdir()
    monkeypatch.setenv("XCMAX_RELAY_PERSISTENT_WORKTREE", "0")
    git = GitWorkspaceManager("relay", "Relay").git

    def checked(cwd, *args):
        git(str(cwd), *args).check_returncode()

    checked(repo, "init")
    checked(repo, "config", "user.name", "Relay")
    checked(repo, "config", "user.email", "relay@example.test")
    checked(repo, "config", "status.showUntrackedFiles", "no")
    checked(repo, "commit", "--allow-empty", "-m", "published")
    checked(repo, "init", "--bare", str(remote))
    checked(repo, "remote", "add", "origin", str(remote))
    checked(repo, "push", "origin", "HEAD:refs/heads/task")
    checked(repo, "worktree", "add", "--detach", str(worktree), "HEAD")
    late = worktree / "late.txt"

    def git_with_late_result(cwd, *args, timeout):
        result = git(cwd, *args, timeout=timeout)
        if args[0] == "for-each-ref":
            assert result.returncode == 0 and result.stdout.strip()
            late.write_text("arrived after the archive check", encoding="utf-8")
        return result

    manager = GitWorkspaceManager("relay", "Relay", git_with_late_result)
    assert manager.remove_worktree(str(repo), str(worktree)) == "workspace_cleanup_unverified"
    assert late.read_text(encoding="utf-8") == "arrived after the archive check"
    assert manager.remove_worktree(str(repo), str(worktree)) == "workspace_dirty"


@pytest.mark.parametrize("command", ["status", "for-each-ref", "remove"])
def test_cleanup_timeout_returns_existing_unverified_receipt(command, monkeypatch):
    monkeypatch.setenv("XCMAX_RELAY_PERSISTENT_WORKTREE", "0")

    def git_with_timeout(cwd, *args, timeout):
        if command in args:
            raise subprocess.TimeoutExpired(["git", *args], timeout)
        stdout = "refs/remotes/origin/task\n" if args[0] == "for-each-ref" else ""
        return subprocess.CompletedProcess(args, 0, stdout=stdout, stderr="")

    manager = GitWorkspaceManager("relay", "Relay", git_with_timeout)
    assert manager.remove_worktree("/repo", "/worktree") == "workspace_cleanup_unverified"
