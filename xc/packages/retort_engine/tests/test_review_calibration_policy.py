from __future__ import annotations

from pathlib import Path

from retort_engine.review_calibration_policy import build_review_calibration_policy


def test_review_calibration_policy_enables_weights_from_ready_reports(
    tmp_path: Path,
    write_calibration_reports,
) -> None:
    write_calibration_reports(tmp_path)

    policy = build_review_calibration_policy(tmp_path)

    assert policy["enabled"] is True
    assert policy["weights"]["security"] > 0
    assert policy["weights"]["runtime"] > 0
    assert policy["weights"]["tests"] > 0
    assert policy["summary"]["holdout_ready"] is True
    assert policy["summary"]["adjudication_ready"] is True
    assert policy["summary"]["rollback_ready"] is True
    assert (
        policy["evidence"]["behavior"]
        == "calibration_reports_directly_adjust_review_rank_score_and_publish_order"
    )


def test_review_calibration_policy_disables_weights_when_holdout_is_not_blind(
    tmp_path: Path,
    write_calibration_reports,
) -> None:
    write_calibration_reports(tmp_path, blind=False)

    policy = build_review_calibration_policy(tmp_path)

    assert policy["enabled"] is False
    assert all(value == 0 for value in policy["weights"].values())
    assert policy["summary"]["holdout_ready"] is False
    assert policy["summary"]["rollback_ready"] is True


def test_missing_reports_disable_calibration(tmp_path: Path) -> None:
    policy = build_review_calibration_policy(tmp_path)
    assert policy["enabled"] is False
    assert not any(policy["weights"].values())
