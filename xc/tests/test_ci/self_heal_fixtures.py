"""GitHub workflow and issue responses for incident freshness and recovery tests."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

CI_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts" / "ci"
if str(CI_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CI_SCRIPTS))

import ai_self_heal as heal
import self_heal_freshness as fr

REPO = "o/r"
OLD, NEW = "a" * 40, "b" * 40
WF = "CI - Backend Python"
WF_PATH = ".github/workflows/modstore-ci-backend-python.yml"


class FakeGitHub:
    """按 path 返回预置响应；记录调用。value 为 Exception 时抛出（模拟网络故障）。"""

    def __init__(
        self,
        *,
        run: dict[str, Any] | None = None,
        pr_head: str = NEW,
        pr_state: str = "open",
        branch_head: str | None = NEW,
        successes: list[dict[str, Any]] | None = None,
        issues: list[dict[str, Any]] | None = None,
        fail: str = "",
    ) -> None:
        self.run = {
            "id": 7,
            "name": WF,
            "workflow_id": 99,
            "path": WF_PATH,
            "head_sha": OLD,
            "head_branch": "feat/x",
            "event": "pull_request",
            "run_attempt": 1,
            "conclusion": "failure",
            "status": "completed",
            "created_at": "2026-10-10T10:00:00Z",
            "pull_requests": [{"number": 5}],
            **(run or {}),
        }
        self.pr_head, self.pr_state, self.branch_head = pr_head, pr_state, branch_head
        self.successes, self.issues, self.fail = successes or [], issues or [], fail
        self.calls: list[str] = []

    def __call__(self, path: str, params: dict[str, Any]) -> tuple[int, Any]:
        self.calls.append(path)
        if self.fail and self.fail in path:
            raise fr.LookupFailed(f"simulated outage on {path}")
        if path == f"/repos/{REPO}/actions/runs/7":
            return 200, self.run
        if path.endswith("/runs"):
            return 200, {"workflow_runs": self.successes}
        if path == f"/repos/{REPO}/pulls/5":
            return 200, {"state": self.pr_state, "head": {"sha": self.pr_head}}
        if "/branches/" in path:
            return (
                (404, None)
                if self.branch_head is None
                else (200, {"commit": {"sha": self.branch_head}})
            )
        if path == f"/repos/{REPO}/issues":
            return 200, self.issues
        for issue in self.issues:
            if path == f"/repos/{REPO}/issues/{issue.get('number')}":
                return 200, issue
        return 500, None


def _bound_ci_run(**changes: Any) -> dict:
    repository = {"id": 1, "full_name": REPO}
    return {
        **FakeGitHub().run,
        "repository": dict(repository),
        "head_repository": dict(repository),
        "pull_requests": [
            {
                "number": 5,
                "head": {"ref": "feat/x", "sha": OLD, "repo": dict(repository)},
                "base": {"ref": "main", "sha": NEW, "repo": dict(repository)},
            }
        ],
        **changes,
    }


BOT = {"login": "github-actions[bot]", "type": "Bot"}


def _incident(**over: Any) -> dict:
    return {
        "number": 1,
        "state": "open",
        "user": BOT,
        "labels": [{"name": "auto-incident"}, {"name": "ai-implement"}],
        "html_url": f"https://github.com/{REPO}/issues/1",
        "body": f"- Workflow: `{WF}`\n- Run ID: `7`\n- Branch: `feat/x`\n- Head Repository: `{REPO}`\n- Self-Heal-Run: `7/1`\n",
        **over,
    }


class RecoveryGitHub(FakeGitHub):
    def __init__(self, *, comments=None, implementation_run=None, **kw):
        super().__init__(
            pr_head=kw.pop("pr_head", OLD), issues=kw.pop("issues", [_incident()]), **kw
        )
        self.comments = comments or []
        self.implementation_run = {
            "id": 9,
            "workflow_id": 100,
            "path": heal.recovery.IMPLEMENT_PATH,
            "event": "workflow_dispatch",
            "head_branch": "main",
            "status": "completed",
            "conclusion": "failure",
            "run_attempt": 1,
            **(implementation_run or {}),
        }

    def __call__(self, path, params):
        if path == f"/repos/{REPO}/issues/1/comments":
            return 200, self.comments
        if path == f"/repos/{REPO}/actions/runs/9":
            return 200, self.implementation_run
        return super().__call__(path, params)


def _recover(gh: RecoveryGitHub, *, dry_run=False, rerun_status=201):
    writes, dispatches = [], []

    def write(method, path, body):
        writes.append((method, path, body))
        if path.endswith("/rerun-failed-jobs"):
            return rerun_status, {}
        return (201 if method == "POST" else 200), {"id": 900 + len(writes)}

    result = heal.recovery.reconcile_one(
        gh.issues[0],
        repo=REPO,
        get=gh,
        write=write,
        dry_run=dry_run,
        dispatch=lambda *a, **kw: dispatches.append((a, kw)) or True,
    )
    return result, writes, dispatches
