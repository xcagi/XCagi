"""Actual Git worktrees, a host-side pytest, an isolated bare remote and a Codex CLI fixture."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.application.super_employee import engineering
from app.application.workspaces import WorkspaceRegistry


def git(cwd, *args):
    return subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, check=True, text=True
    ).stdout.strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "logic.py").write_text("value = 0\n")
    (root / "test_logic.py").write_text(
        "from logic import value\n\ndef test_value():\n    assert value == 1\n"
    )
    (root / "pytest.ini").write_text("[pytest]\n")
    (root / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n")
    git(root, "add", ".")
    git(root, "commit", "-m", "baseline")
    remote = tmp_path / "origin.git"
    git(root, "init", "--bare", str(remote))
    git(root, "remote", "add", "origin", str(remote))
    registry = WorkspaceRegistry({"workspaces": {"demo": {"root": str(root)}}})
    monkeypatch.setattr(engineering, "get_workspace_registry", lambda: registry)

    fake = tmp_path / "codex-fixture"
    fake.write_text(
        "#!" + sys.executable + "\n"
        "import os, sys\nfrom pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "assert 'GITHUB_TOKEN' not in os.environ and 'XCMAX_FACTORY_CAPABILITY_TOKEN' not in os.environ\n"
        "assert 'sandbox_workspace_write.network_access=false' in args\n"
        "if 'exec' in args:\n"
        "    assert args[args.index('--sandbox') + 1] == 'workspace-write'\n"
        "    value = 0 if 'FAIL_TEST' in args[-1] else 1\n"
        "    Path('logic.py').write_text(f'value = {value}  # delivered\\n')\n"
        "    Path(args[args.index('--output-last-message')+1]).write_text('done')\n"
        "elif 'sandbox' in args:\n"
        "    cmd=args[args.index('--')+1:]\n"
        "    os.execvpe(cmd[0], cmd, os.environ)\n"
        "else: sys.exit(1)\n"
    )
    fake.chmod(0o700)
    monkeypatch.setenv("XCMAX_CODEX_CLI_PATH", str(fake))
    monkeypatch.setenv("XCMAX_CODEX_SANDBOX_MODE", "danger-full-access")
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-be-inherited")
    monkeypatch.setenv("XCMAX_FACTORY_CAPABILITY_TOKEN", "must-not-be-inherited")
    monkeypatch.delenv("XCMAX_ENGINEERING_VERIFY_CMD", raising=False)
    monkeypatch.delenv("XCMAX_CLAUDE_VERIFY_CMD", raising=False)
    return root, remote


@pytest.mark.parametrize("publish", [False, True])
def test_real_worktree_commit_tests_readback_and_publication(project, publish):
    root, remote = project
    args = {
        "workspace_id": "demo",
        "task": "change value",
        "request_id": "original",
        "publish": publish,
    }
    binding = engineering.engineering_workspace_binding("demo")
    result = engineering.run_engineering(**args, expected_binding=binding)
    assert result["success"], result
    assert git(root, "rev-parse", "HEAD") == binding["base_commit"]
    assert git(root, "status", "--porcelain") == ""
    assert git(root, "show", result["commit"] + ":logic.py") == "value = 1  # delivered"
    assert result["changed_files"] == ["logic.py"]
    check = result["verification"][0]
    assert check["exit_code"] == 0 and "1 passed" in check["output_tail"]
    assert bool(git(remote, "branch", "--list", result["branch"])) is publish

    verify = {"workspace_id": "demo", "request_id": "original", "publish": publish}
    assert engineering.verify_engineering(**verify, result=result)
    assert not engineering.verify_engineering(**verify, result={**result, "commit": "fake"})
    assert engineering.run_engineering(**args, expected_binding=binding) == result
    assert not engineering.run_engineering(**{**args, "task": "different"})["success"]
    if publish:
        git(remote, "update-ref", "-d", f"refs/heads/{result['branch']}")
        assert not engineering.verify_engineering(**verify, result=result)
    else:
        _, record, _ = engineering._paths(binding, "original")
        (record / "check-0.log").write_text("different output")
        assert not engineering.verify_engineering(**verify, result=result)


def test_failed_project_test_retains_local_work_without_publication(project):
    root, remote = project
    args = {"workspace_id": "demo", "task": "FAIL_TEST", "request_id": "failure", "publish": True}
    result = engineering.run_engineering(**args)
    assert result["success"] is False
    assert result["error_code"] == "engineering_verification_failed"
    assert "1 failed" in result["verification"][0]["output_tail"]
    assert result["workspace_preserved"] and Path(result["workspace"]).is_dir()
    assert git(remote, "branch", "--list") == ""
    assert git(root, "branch", "--show-current") == "main"
    assert engineering.run_engineering(**args)["error_code"] == "engineering_reconciliation_failed"


def test_reject_unregistered_workspace_or_rebound_verifier(project, monkeypatch):
    root, _ = project
    args = {"task": "change value", "request_id": "scope", "publish": False}
    assert not engineering.run_engineering(workspace_id="unknown", **args)["execution_started"]
    binding = engineering.engineering_workspace_binding("demo")
    monkeypatch.setenv("XCMAX_ENGINEERING_VERIFY_CMD", "unexpected-check")
    result = engineering.run_engineering(workspace_id="demo", **args, expected_binding=binding)
    assert not result["execution_started"]
    assert git(root, "branch", "--list", "xiaox/*") == ""


def test_verify_existing_commit_has_no_edit_commit_or_push(project, monkeypatch):
    root, remote = project
    baseline = git(root, "rev-parse", "HEAD")
    monkeypatch.setenv(
        "XCMAX_ENGINEERING_VERIFY_CMD",
        f'{sys.executable} -c "import logic; assert logic.value == 0"',
    )
    args = {
        "workspace_id": "demo",
        "task": "check current repository",
        "operation": "verify",
        "request_id": "readback",
        "publish": False,
    }
    result = engineering.run_engineering(**args)
    assert result["success"], result
    assert result["commit"] == result["base_commit"] == baseline
    assert result["changed_files"] == [] and result["published"] is False
    assert git(remote, "branch", "--list") == ""
    assert engineering.verify_engineering(
        workspace_id="demo", request_id="readback", publish=False, operation="verify", result=result
    )
    assert not engineering.run_engineering(**{**args, "publish": True})["execution_started"]


def test_check_discovery_mixed_packages_require_coverage(tmp_path):
    (tmp_path / "package.json").write_text('{"scripts":{"test":"jest"}}')
    (tmp_path / "pyproject.toml").write_text("")
    assert engineering._checks(tmp_path, ["logic.py"]) == [
        (tmp_path, [sys.executable, "-m", "pytest", "-q"])
    ]
    with pytest.raises(ValueError):
        engineering._checks(tmp_path, ["logic.py", "system/solver.rs"])


def test_missing_explicit_self_workspace_stops_at_original_project(tmp_path, monkeypatch):
    from app.application import workspaces

    missing = tmp_path / "deleted-project"
    monkeypatch.setenv("XCMAX_REPO_ROOT", str(missing))
    registry = WorkspaceRegistry({"workspaces": {"xcmax": {"root": "${XCMAX_REPO_ROOT}"}}})
    assert registry.get("xcmax").root == missing
    with pytest.raises(workspaces.WorkspaceError):
        registry.checkout(registry.get("xcmax"), task_id="missing")
    monkeypatch.setattr(engineering, "get_workspace_registry", lambda: registry)
    result = engineering.run_engineering(
        workspace_id="xcmax", task="change", request_id="missing", publish=False
    )
    assert not result["execution_started"]


def test_cannot_publish_after_revocation(project):
    root, remote = project

    def revoked():
        raise PermissionError("revoked")

    result = engineering.run_engineering(
        workspace_id="demo",
        task="change value",
        request_id="revoked",
        publish=True,
        before_publish=revoked,
    )
    assert not result["success"] and result["error_code"] == "engineering_publication_failed"
    assert result["commit"] == git(root, "rev-parse", result["branch"])
    assert git(remote, "branch", "--list") == ""


def test_draft_pr_exact_head_base_ci_and_no_duplicate_creation(project, monkeypatch):
    from app.application.super_employee import engineering_pr

    root, remote = project
    repo = "acme/registered"
    github = f"https://github.com/{repo}.git"
    local_git = engineering._git

    def hosted_origin(cwd, *arguments, **kwargs):
        if arguments[:3] == ("remote", "get-url", "--push"):
            return github
        return local_git(cwd, *(str(remote) if x == github else x for x in arguments), **kwargs)

    monkeypatch.setattr(engineering, "_git", hosted_origin)

    base = git(root, "rev-parse", "main")
    prs = []
    posts = []

    def github_api(*args, payload=None):
        if "pr" in args:
            assert args[:2] == ("pr", "view")
            return {
                "headRefOid": prs[0]["head"]["sha"],
                "statusCheckRollup": [{"status": "QUEUED"}],
            }
        if args[-1] == f"repos/{repo}/branches/main":
            return {"commit": {"sha": base}}
        if "GET" in args:
            assert f"repos/{repo}/pulls" in args
            return prs
        if "POST" in args:
            posts.append(payload)
            assert payload["draft"] is True and payload["base"] == "main"
            head = {
                "repo": {"full_name": repo},
                "ref": payload["head"],
                "sha": git(remote, "rev-parse", payload["head"]),
            }
            prs.append(
                {
                    "number": 41,
                    "html_url": f"https://github.com/{repo}/pull/41",
                    "head": head,
                    "base": {"repo": {"full_name": repo}, "ref": "main", "sha": base},
                    "draft": True,
                    "state": "open",
                }
            )
            # A lost POST response is recovered by readback without another POST.
            raise subprocess.TimeoutExpired("gh", 90)
        assert args[-1] == f"repos/{repo}/pulls/41"
        return prs[0]

    monkeypatch.setattr(engineering_pr, "_gh", github_api)
    args = {
        "workspace_id": "demo",
        "task": "change value",
        "request_id": "new-pr",
        "open_pr": True,
        "publish": True,
    }
    result = engineering.run_engineering(**args)
    assert result["success"], result
    assert result["pull_request"]["number"] == 41
    assert result["pull_request"]["ci_status"] == "pending"
    assert len(posts) == 1
    verify = {k: v for k, v in args.items() if k != "task"}
    assert engineering.verify_engineering(**verify, result=result)
    assert engineering.run_engineering(**args) == result
    assert len(posts) == 1
    prs[0]["draft"] = False
    assert engineering.verify_engineering(**verify, result=result)
    prs[0]["merged_at"] = "2026-11-01T02:00:00Z"
    git(remote, "update-ref", "-d", f"refs/heads/{result['branch']}")
    assert engineering.verify_engineering(**verify, result=result)
    prs[0]["head"]["sha"] = "a" * 40
    assert not engineering.verify_engineering(**verify, result=result)


def test_pr_destination_and_side_effect_preconditions(project):
    from app.application.super_employee.engineering_pr import github_repository

    assert github_repository("git@github.com:acme/repo.git") == "acme/repo"
    with pytest.raises(ValueError):
        github_repository("https://evil.example/github.com/acme/repo")
    args = {"workspace_id": "demo", "task": "change", "request_id": "no-github", "open_pr": True}
    assert not engineering.run_engineering(**args, publish=False)["execution_started"]
    assert not engineering.run_engineering(**args, publish=True, operation="verify")[
        "execution_started"
    ]
    assert not engineering.run_engineering(**args, publish=True)["execution_started"]


_NATIVE_PATCH = (
    "diff --git a/logic.py b/logic.py\n"
    "--- a/logic.py\n+++ b/logic.py\n@@ -1 +1 @@\n-value = 0\n+value = 1\n"
)


def test_native_patch_uses_original_worktree_and_receipt_without_agent(project, monkeypatch):
    root, remote = project
    monkeypatch.setattr(engineering, "_edit", lambda *args: pytest.fail("delegated to another agent"))
    args = {
        "workspace_id": "demo",
        "request_id": "native-patch",
        "task": "修复计算",
        "patch": _NATIVE_PATCH,
        "publish": True,
    }
    result = engineering.run_engineering(**args)
    assert result["success"], result
    assert git(root, "show", result["commit"] + ":logic.py") == "value = 1"
    assert git(root, "status", "--porcelain") == ""
    assert git(remote, "rev-parse", result["branch"]) == result["commit"]
    assert engineering.run_engineering(**args) == result
    verify = {"workspace_id": "demo", "request_id": "native-patch", "publish": True}
    assert engineering.verify_engineering(**verify, result=result, patch=_NATIVE_PATCH)
    assert not engineering.verify_engineering(**verify, result=result, patch=_NATIVE_PATCH + "\n")
    assert not engineering.run_engineering(**{**args, "patch": _NATIVE_PATCH + "\n"})["success"]


def test_native_patch_invalid_and_failed_checks_never_publish(project, monkeypatch):
    root, remote = project
    monkeypatch.setattr(engineering, "_edit", lambda *args: pytest.fail("delegated to another agent"))
    args = {"workspace_id": "demo", "task": "修复计算", "publish": True}
    invalid = engineering.run_engineering(
        **args, request_id="invalid-patch", patch=_NATIVE_PATCH.replace("-value = 0", "-value = 9")
    )
    assert not invalid["success"] and invalid["error_code"] == "engineering_coding_failed"
    outside = (
        "diff --git a/../outside b/../outside\n"
        "new file mode 100644\n--- /dev/null\n+++ b/../outside\n@@ -0,0 +1 @@\n+bad\n"
    )
    escaped = engineering.run_engineering(**args, request_id="escape-patch", patch=outside)
    assert not escaped["success"] and escaped["error_code"] == "engineering_coding_failed"
    assert not (root.parent / ".xcmax-worktrees" / "outside").exists()
    failed = engineering.run_engineering(
        **args, request_id="failed-patch", patch=_NATIVE_PATCH.replace("+value = 1", "+value = 2")
    )
    assert not failed["success"] and failed["error_code"] == "engineering_verification_failed"
    assert not engineering.run_engineering(
        workspace_id="demo",
        task="verify",
        publish=False,
        request_id="verify-patch",
        operation="verify",
        patch=_NATIVE_PATCH,
    )["execution_started"]
    assert git(remote, "branch", "--list") == ""
    assert (root / "logic.py").read_text() == "value = 0\n"
