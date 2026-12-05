"""Retry a current CI failure once, then read the same GitHub attempt to completion."""

from __future__ import annotations

import os
import time
from pathlib import Path

from . import ai_self_heal as heal
from . import self_heal_freshness as freshness


def retry(event, repo, get, write, *, sleep=time.sleep, clock=time.monotonic):
    run_id = int(event["id"])
    decision = freshness.evaluate(
        workflow=event["name"], run_id=run_id, repo=repo, get=get, event_run=event
    )
    freshness.record(decision)
    if decision.action == freshness.SKIP:
        return "skipped"
    if decision.action != freshness.PROCEED:
        raise ValueError(decision.reason)
    if (
        decision.disposition != "current"
        or decision.head_repo.casefold() != repo.casefold()
        or event.get("conclusion") != "failure"
        or heal.is_autonomy_branch(decision.head_branch)
    ):
        return "skipped"
    if decision.run_attempt != 1:
        return "failure"

    path = f"/repos/{repo}/actions/runs/{run_id}"
    # A lost response can follow an accepted write. Recover by reading only.
    try:
        status, _ = write("POST", path + "/rerun-failed-jobs", {})
    except (OSError, heal.httpx.TransportError):
        status = 0
    ambiguous = status == 0 or status >= 500
    if status != 201 and not ambiguous:
        raise ValueError(f"GitHub rerun request returned HTTP {status}")
    # Admission is not recovery. Only the new attempt on the original SHA counts.
    start = clock()
    deadline = start + 120 * 60
    while clock() < deadline:
        try:
            observed = freshness._get(get, path)
        except freshness.LookupFailed:
            sleep(20)
            continue
        if (
            observed.get("id") != run_id
            or observed.get("head_sha") != decision.source_sha
            or observed.get("workflow_id") != decision.workflow_id
            or observed.get("path") != decision.workflow_path
        ):
            raise ValueError("GitHub rerun identity changed")
        attempt = observed.get("run_attempt")
        if attempt not in {1, 2}:
            raise ValueError("GitHub rerun superseded or missing")
        if ambiguous and attempt == 1 and clock() - start >= 120:
            raise TimeoutError("GitHub rerun admission is unconfirmed; no automatic resubmission")
        if attempt == 2 and observed.get("status") == "completed":
            conclusion = observed.get("conclusion")
            if conclusion in {"success", "failure"}:
                return conclusion
            raise ValueError(f"GitHub rerun ended with {conclusion}")
        sleep(20)
    raise TimeoutError("GitHub rerun has no terminal receipt")


if __name__ == "__main__":
    repo = os.environ["GITHUB_REPOSITORY"]
    token = os.environ["GITHUB_TOKEN"]
    event = freshness.event_workflow_run()
    result = retry(event, repo, heal._github_getter(token, repo), heal._github_writer(token, repo))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print(f"conclusion={result}", file=output)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a", encoding="utf-8") as summary:
        print(
            f"CI readback: [run {event['id']}](https://github.com/{repo}/actions/runs/{event['id']}) — {result}",
            file=summary,
        )
