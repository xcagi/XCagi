"""One exact GitHub run owns retry, receipt and escalation."""

from unittest.mock import Mock

import pytest

from scripts.ci import native_ci_retry as native

REPO = "xcagi/XCagi"
SHA = "a" * 40
RUN = {
    "id": 15,
    "name": "XCagi engineering checks",
    "workflow_id": 7,
    "path": ".github/workflows/engineering-checks.yml",
    "head_sha": SHA,
    "head_branch": "main",
    "head_repository": {"full_name": REPO, "id": 6},
    "event": "push",
    "created_at": "2026-11-01T00:00:00Z",
    "status": "completed",
    "conclusion": "failure",
    "run_attempt": 1,
}


def read(values, *, head=SHA):
    values = iter(values)

    def get(path, params):
        if path.endswith("/actions/runs/15"):
            return 200, next(values)
        if path.endswith("/actions/workflows/7/runs"):
            return 200, {"workflow_runs": []}
        if path.endswith("/branches/main"):
            return 200, {"commit": {"sha": head}}
        raise AssertionError(path)

    return get


@pytest.mark.parametrize("conclusion", ["success", "failure"])
def test_checks_second_attempt_after_one_native_retry(conclusion):
    write = Mock(return_value=(201, None))
    done = {**RUN, "run_attempt": 2, "conclusion": conclusion}
    receipt = native.retry(RUN, REPO, read([RUN, RUN, done]), write, sleep=lambda _: None)
    assert receipt == conclusion
    write.assert_called_once_with("POST", f"/repos/{REPO}/actions/runs/15/rerun-failed-jobs", {})


@pytest.mark.parametrize(
    "kwargs", [{"head_sha": "f" * 40}, {"run_attempt": 3}, {"conclusion": "cancelled"}]
)
def test_other_sha_attempt_or_cancellation_cannot_prove_recovery(kwargs):
    write = Mock(return_value=(201, None))
    changed = {**RUN, "run_attempt": 2, "conclusion": "success", **kwargs}
    with pytest.raises(ValueError):
        native.retry(RUN, REPO, read([RUN, changed]), write)
    assert write.call_count == 1


def test_stale_failure_never_retries():
    write = Mock()
    assert native.retry(RUN, REPO, read([RUN], head="b" * 40), write) == "skipped"
    write.assert_not_called()


def test_lost_post_response_reads_back_without_resubmission():
    write = Mock(side_effect=TimeoutError("response lost"))
    done = {**RUN, "run_attempt": 2, "conclusion": "success"}
    assert native.retry(RUN, REPO, read([RUN, done]), write) == "success"
    assert write.call_count == 1


def test_denied_post_cannot_claim_recovery():
    write = Mock(return_value=(403, {}))
    with pytest.raises(ValueError, match="403"):
        native.retry(RUN, REPO, read([RUN]), write)
    assert write.call_count == 1
