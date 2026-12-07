"""Shared GitHub pull, check-run and workflow facts for CI contract tests."""

import copy
from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

from scripts.ci import para_pr_coordination as coordination
from scripts.ci import para_pr_state as facts

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)
MAIN, HEAD, CHILD, MERGE = (letter * 40 for letter in "abcd")
REQUIRED = [{"context": "backend-test", "app_id": 15368}]


class StateFacts:
    def __init__(self):
        repo = {"id": facts.REPOSITORY_ID, "full_name": facts.REPOSITORY}
        self.repo = repo
        self.branch = {
            "name": "main",
            "commit": {"sha": MAIN},
            "protected": True,
            "protection": {
                "required_status_checks": {"contexts": ["backend-test"], "checks": REQUIRED}
            },
        }
        self.protection = {
            **copy.deepcopy(self.branch["protection"]),
            "required_pull_request_reviews": None,
        }
        self.protection_error = None
        self.rulesets = []
        self.pulls = {}
        for number, head, base, state in (
            (1, HEAD, "main", "open"),
            (2, CHILD, "feature/1", "closed"),
        ):
            self.pulls[number] = {
                "number": number,
                "id": 100 + number,
                "title": f"Work {number}",
                "html_url": f"https://github.com/{facts.REPOSITORY}/pull/{number}",
                "state": state,
                "draft": False,
                "merged": state == "closed",
                "merge_commit_sha": MERGE if state == "closed" else None,
                "head": {"sha": head, "ref": f"feature/{number}", "repo": repo},
                "base": {"sha": MAIN if base == "main" else HEAD, "ref": base, "repo": repo},
                "changed_files": 1,
                "user": {"login": "author"},
                "assignees": [],
                "labels": [],
                "created_at": NOW.isoformat(),
                "updated_at": NOW.isoformat(),
                "mergeable": True,
                "mergeable_state": "clean",
            }
        self.checks = {
            sha: [
                {
                    "id": 20 + number,
                    "head_sha": sha,
                    "name": "backend-test",
                    "app": {"id": 15368},
                    "status": "completed",
                    "conclusion": "success",
                }
            ]
            for number, sha in enumerate((HEAD, CHILD, MAIN))
        }
        self.statuses = {}
        self.reviews = {1: [], 2: []}
        self.threads = {1: [], 2: []}
        self.ancestry = {(MERGE, HEAD): True}
        self.open_reads = 0
        self.on_open_read = None

    def read(self, path, method="GET", body=None):
        assert method == "GET", "fact collection must not mutate GitHub"
        url = urlsplit(path)
        route, query = url.path, parse_qs(url.query)
        page = int(query.get("page", [1])[0])
        if not route:
            return copy.deepcopy(self.repo)
        if route == "branches/main":
            return copy.deepcopy(self.branch)
        if route == "branches/main/protection":
            if self.protection_error:
                raise coordination.GitHubAPIError("protection unavailable", self.protection_error)
            return copy.deepcopy(self.protection)
        if route == "rulesets":
            return copy.deepcopy(self.rulesets) if page == 1 else []
        if route == "pulls":
            state = query["state"][0]
            if state == "open":
                self.open_reads += 1
                if self.on_open_read:
                    self.on_open_read(self.open_reads)
            rows = [row for row in self.pulls.values() if row["state"] == state]
            limit = int(query.get("per_page", [100])[0])
            return copy.deepcopy(rows[(page - 1) * limit : page * limit])
        if route.startswith("pulls/"):
            parts = route.split("/")
            number = int(parts[1])
            if len(parts) == 2:
                return copy.deepcopy(self.pulls[number])
            if parts[2] == "files":
                return (
                    [{"filename": "xc/app/shared.py", "status": "modified"}] if page == 1 else []
                )
            if parts[2] == "reviews":
                return copy.deepcopy(self.reviews[number]) if page == 1 else []
        if route.startswith("commits/"):
            _, sha, resource = route.split("/")
            if resource == "check-runs":
                return {
                    "total_count": len(self.checks.get(sha, [])),
                    "check_runs": copy.deepcopy(self.checks.get(sha, [])),
                }
            if resource == "statuses":
                return copy.deepcopy(self.statuses.get(sha, [])) if page == 1 else []
        if route.startswith("compare/"):
            source, target = route.removeprefix("compare/").split("...")
            included = self.ancestry.get((source, target), self.ancestry.get(source, False))
            return {
                "base_commit": {"sha": source},
                "merge_base_commit": {"sha": source if included else "e" * 40},
                "status": "ahead" if included else "diverged",
                "behind_by": 0 if included else 1,
            }
        if route.startswith("contents/"):
            return {"type": "file", "sha": "e" * 40}
        if route == "issues":
            return []
        raise AssertionError(path)

    def read_threads(self, number):
        return copy.deepcopy(self.threads[number])

    def snapshot(self):
        return facts.collect_snapshot(self.read, self.read_threads, now=NOW)


class CheckFacts(StateFacts):
    def __init__(self):
        super().__init__()
        self.checks, self.workflows, self.jobs, self.registry = {}, {}, {}, {}
        self.attempts, self.contents = {}, {}
        self.add_execution(1, run_id=1001, check_id=20, suite_id=101)
        self.add_execution(2, run_id=1002, check_id=21, suite_id=102)

    def add_execution(self, number, *, run_id, check_id, suite_id, attempt=1, workflow_id=301):
        pull = self.pulls[number]
        association = {key: copy.deepcopy(pull[key]) for key in ("number", "id", "head", "base")}
        path = ".github/workflows/fhd-ci-cd.yml"
        start = NOW.replace(hour=11, minute=59).isoformat()
        check = {
            "id": check_id,
            "head_sha": pull["head"]["sha"],
            "name": "backend-test",
            "app": {"id": 15368},
            "status": "completed",
            "conclusion": "success",
            "completed_at": NOW.isoformat(),
            "check_suite": {"id": suite_id},
            "pull_requests": [association],
            "details_url": f"https://github.com/{facts.REPOSITORY}/actions/runs/{run_id}/job/{check_id}",
        }
        self.checks.setdefault(check["head_sha"], []).append(check)
        self.workflows[run_id] = {
            "id": run_id,
            "workflow_id": workflow_id,
            "path": path,
            "event": "pull_request",
            "head_sha": check["head_sha"],
            "head_branch": pull["head"]["ref"],
            "check_suite_id": suite_id,
            "run_attempt": attempt,
            "status": "completed",
            "conclusion": "success",
            "pull_requests": [copy.deepcopy(association)],
            "repository": copy.deepcopy(self.repo),
            "head_repository": copy.deepcopy(pull["head"]["repo"]),
            "created_at": start,
            "updated_at": NOW.isoformat(),
        }
        self.registry[workflow_id] = {"id": workflow_id, "path": path, "state": "active"}
        self.jobs[run_id] = [self.job(check, run_id, attempt)]
        return check

    def job(self, check, run_id, attempt):
        return {
            "id": check["id"],
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": check["head_sha"],
            "name": check["name"],
            "check_run_url": f"https://api.github.com/repos/{facts.REPOSITORY}/check-runs/{check['id']}",
            "started_at": NOW.replace(hour=11, minute=59).isoformat(),
            "completed_at": NOW.isoformat(),
            "runner_id": 1,
            "runner_name": "original-runner",
            "steps": [],
        }

    def evidence(self, number=1):
        return facts.check_evidence(
            self.read,
            self.pulls[number]["head"]["sha"],
            REQUIRED,
            pull=self.pulls[number],
            verify_runs=True,
            main_sha=self.branch["commit"]["sha"],
        )

    def read(self, path, method="GET", body=None):
        assert method == "GET", "fact collection must not mutate GitHub"
        url = urlsplit(path)
        route, query = url.path, parse_qs(url.query)
        page = int(query.get("page", [1])[0])
        if route.startswith("commits/") and route.endswith("/check-runs"):
            rows = self.checks.get(route.split("/")[1], [])
            return {
                "total_count": len(rows),
                "check_runs": copy.deepcopy(rows[(page - 1) * 100 : page * 100]),
            }
        if route == "actions/runs":
            rows = [
                run for run in self.workflows.values() if run["head_sha"] == query["head_sha"][0]
            ]
            return {
                "total_count": len(rows),
                "workflow_runs": copy.deepcopy(rows[(page - 1) * 100 : page * 100]),
            }
        if route.startswith("actions/workflows/"):
            return copy.deepcopy(self.registry[int(route.split("/")[2])])
        if route.startswith("actions/runs/"):
            parts = route.split("/")
            run_id = int(parts[2])
            if len(parts) == 3:
                return copy.deepcopy(self.workflows[run_id])
            if parts[3] == "attempts":
                return copy.deepcopy(
                    self.attempts.get((run_id, int(parts[4])), self.workflows[run_id])
                )
            if parts[3] == "jobs":
                checks = {row["id"]: row for rows in self.checks.values() for row in rows}
                rows = copy.deepcopy(self.jobs[run_id])
                for row in rows:
                    check = checks.get(row["id"], {})
                    for field in ("status", "conclusion"):
                        row.setdefault(field, check.get(field))
                return {"total_count": len(rows), "jobs": rows[(page - 1) * 100 : page * 100]}
        if route.startswith("contents/"):
            return copy.deepcopy(
                self.contents.get(
                    (route.removeprefix("contents/"), query["ref"][0]),
                    {"type": "file", "sha": "e" * 40},
                )
            )
        return super().read(path, method, body)
