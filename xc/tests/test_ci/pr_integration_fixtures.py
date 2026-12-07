"""Pull-request facts, lease state, and temporary Git repositories shared by integration tests."""

import copy
import subprocess
from datetime import UTC, datetime

import pytest

from scripts.ci import para_pr_coordination as coordination
from scripts.ci import para_pr_integration as integration
from scripts.ci import para_pr_state as engineering_state
from tests.test_ci.pr_state_fixtures import CheckFacts as GitHubFacts

SHA = "a" * 40
MAIN = "b" * 40
NOW = datetime(2026, 11, 30, 18, 0, tzinfo=UTC)


def _pull(number, *, head=SHA, labels=(), merged=False):
    return {
        "number": number,
        "id": 100 + number,
        "title": f"PR {number}",
        "html_url": f"https://github.com/{integration.REPOSITORY}/pull/{number}",
        "created_at": "2026-11-19T00:00:00Z",
        "state": "closed" if merged else "open",
        "draft": False,
        "merged": merged,
        "merge_commit_sha": "e" * 40 if merged else None,
        "user": {"login": "maintainer"},
        "base": {"ref": "main", "repo": {"full_name": integration.REPOSITORY}},
        "head": {"sha": head, "ref": f"feature/{number}"},
        "labels": [{"name": label} for label in labels],
    }


class LeaseFacts:
    """Local GitHub responses; this is not live GitHub or production evidence."""

    def __init__(self):
        self.pull = _pull(2)
        self.pull.update(updated_at=NOW.isoformat(), changed_files=1)
        repo = {"id": coordination.REPOSITORY_ID, "full_name": coordination.REPOSITORY}
        self.pull["base"].update(sha=MAIN, repo=repo)
        self.pull["head"]["repo"] = repo
        self.branch = {
            "commit": {"sha": MAIN},
            "protected": True,
            "protection": {
                "required_status_checks": {
                    "contexts": ["contract"],
                    "checks": [{"context": "contract", "app_id": 15368}],
                }
            },
        }
        self.files = [{"filename": "xc/app/runtime.py", "status": "modified"}]
        self.source = GitHubFacts()
        self.source.branch = self.branch
        self.source.pulls = {2: self.pull}
        self.source.checks = {}
        self.source.workflows = {}
        self.source.jobs = {}
        check = self.source.add_execution(2, run_id=1001, check_id=1, suite_id=101)
        check["name"] = self.source.jobs[1001][0]["name"] = "contract"
        self.runs = self.source.checks[SHA]
        self.reviews = []
        self.threads = []
        self.unavailable = None

    def read(self, path):
        if path == self.unavailable:
            raise coordination.GitHubAPIError("read unavailable", 503)
        if path == "":
            return {"id": coordination.REPOSITORY_ID, "full_name": coordination.REPOSITORY}
        if path == "branches/main":
            return copy.deepcopy(self.branch)
        if path == "branches/main/protection":
            return {
                **copy.deepcopy(self.branch["protection"]),
                "required_pull_request_reviews": None,
            }
        if path.startswith("rulesets?includes_parents=true"):
            return []
        if path.startswith("pulls?state=open"):
            return [copy.deepcopy(self.pull)]
        if path.startswith(("pulls?state=closed", "issues?")):
            return []
        if path.startswith("contents/"):
            return {"type": "file", "sha": "f" * 40}
        if path == "pulls/2":
            return copy.deepcopy(self.pull)
        if path.startswith("pulls/2/files?"):
            page = int(path.rsplit("page=", 1)[1])
            return copy.deepcopy(self.files[(page - 1) * 100 : page * 100])
        if path.startswith("pulls/2/reviews?"):
            return copy.deepcopy(self.reviews)
        return self.source.read(path)

    def read_threads(self, number):
        assert number == 2
        return copy.deepcopy(self.threads)

    def snapshot(self):
        self.pull["changed_files"] = len(self.files)
        return engineering_state.collect_snapshot(self.read, self.read_threads, now=NOW)


class MemoryStateStore:
    """Explicit local CAS adapter; production uses GitHubStateStore's Git CAS."""

    def __init__(self, snapshot, *, ready=True):
        self.state = coordination.new_state(snapshot, now=NOW)
        self.revision = 0
        self.writes = []
        self.fail_read = False
        self.conflict = False
        self.receipts = {}
        if ready:
            self.certify()

    def resolve_receipt(self, evidence):
        """Test-only independent producer, separate from the candidate's ledger fields."""
        return copy.deepcopy(self.receipts[evidence["receipt_id"]])

    def certify(self):
        snapshot = self.state["snapshot"]
        pull = next(row for row in snapshot["pulls"] if row["number"] == 2)
        evidence = {
            "receipt_id": "test-review:" + snapshot["snapshot_id"],
            "snapshot_id": snapshot["snapshot_id"],
            "source_head": pull["head_sha"],
            "reason": "isolated integration fixture",
        }
        self.receipts[evidence["receipt_id"]] = {
            **evidence,
            "verified": True,
            "operation": "READY_FOR_INTEGRATION",
            "kind": "independent_review",
            "source_pr": 2,
            "main_sha": snapshot["main_sha"],
            "required_tests": {"status": "PASS", "sha": pull["head_sha"]},
            "semantic_safety": {"status": "PASS", "source_head": pull["head_sha"]},
        }
        record = self.state["lifecycle"].get("2", {"state": "DISCOVERED"})
        targets = [
            "ANALYZED",
            "CLAIMED",
            "IMPLEMENTING",
            "READY_FOR_REVIEW",
            "READY_FOR_INTEGRATION",
        ]
        if record["state"] != "DISCOVERED":
            targets.insert(0, "BLOCKED")
        for target in targets:
            record = engineering_state.lifecycle_transition(
                record,
                target,
                pull,
                snapshot_id=snapshot["snapshot_id"],
                main_sha=snapshot["main_sha"],
                evidence=evidence,
                verify_receipt=self.resolve_receipt,
            )
        self.state["lifecycle"]["2"] = record

    def read(self):
        if self.fail_read:
            raise coordination.GitHubAPIError("state unavailable", 503)
        coordination.validate_state(self.state)
        return self.revision, copy.deepcopy(self.state)

    def write(self, revision, state, *, authorize=None):
        if authorize is not None:
            assert authorize() is None
        if self.conflict or revision != self.revision:
            raise coordination.CompareAndSwapConflict("state compare-and-swap lost")
        coordination.validate_state(state)
        self.state = copy.deepcopy(state)
        self.revision += 1
        self.writes.append(copy.deepcopy(state))
        return self.revision


@pytest.fixture
def git_scope_repo(tmp_path):
    def git(*args):
        return subprocess.run(
            ["git", "-C", str(tmp_path), *args],
            check=True,
            text=True,
            capture_output=True,
        ).stdout.strip()

    git("init", "--initial-branch=main")
    git("config", "user.name", "Scope fixture")
    git("config", "user.email", "scope@example.test")
    for name in ("allowed.py", "outside.py"):
        (tmp_path / name).write_text("original\n")
    git("add", "allowed.py", "outside.py")
    git("commit", "-m", "scope fixture baseline")
    return tmp_path, git("rev-parse", "HEAD"), git
