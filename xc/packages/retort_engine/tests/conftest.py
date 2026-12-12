"""Shared fixtures for retort_engine tests.

Absorption / core absorb gates on package self-depth, and real CLI absorption
runs in a subprocess. Monkeypatches do not cross that boundary, so tests set
RETORT_ALLOW_EXTERNAL_IMPROVEMENT=1 unless they explicitly assert the blocked path.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

_TEST_ARTIFACT_MASTER_KEY = Fernet.generate_key().decode("ascii")


@pytest.fixture(autouse=True)
def _allow_external_improvement_gate(request, monkeypatch):
    monkeypatch.setenv("RETORT_ARTIFACT_MASTER_KEY", _TEST_ARTIFACT_MASTER_KEY)
    monkeypatch.setenv(
        "RETORT_WORKSPACE_ROOTS",
        os.pathsep.join((str(Path.cwd()), tempfile.gettempdir())),
    )
    if request.node.get_closest_marker("keep_self_depth_gate"):
        monkeypatch.delenv("RETORT_ALLOW_EXTERNAL_IMPROVEMENT", raising=False)
        return

    monkeypatch.setenv("RETORT_ALLOW_EXTERNAL_IMPROVEMENT", "1")


@pytest.fixture
def pin_pr_diff(monkeypatch):
    pins = {}

    def pin(url, raw):
        diff_url = url.removesuffix(".diff") + ".diff"
        digest = hashlib.sha256(raw).hexdigest()
        pins[diff_url] = {"sha256": digest, "bytes": len(raw)}
        monkeypatch.setenv("RETORT_PR_DIFF_SNAPSHOTS", json.dumps(pins))
        return {
            "diff_url": diff_url,
            "input_sha256": digest,
            "review_sha256": digest,
            "byte_range": [0, len(raw)],
            "state": "complete",
            "reason": "pinned_diff",
        }

    return pin


@pytest.fixture
def write_calibration_reports():
    return _write_ready_reports


@pytest.fixture
def calibrated_review(tmp_path, monkeypatch, write_calibration_reports):
    """Use test-only reports without adding operational records to the package."""
    from functools import partial

    from retort_engine import review_calibration_policy as policy

    write_calibration_reports(tmp_path)
    monkeypatch.setattr(
        policy,
        "build_review_calibration_policy",
        partial(policy.build_review_calibration_policy, project=tmp_path),
    )


def _write_ready_reports(root: Path, *, blind: bool = True) -> None:
    docs = root / "docs"
    docs.mkdir(parents=True)
    (docs / "retort_pr_holdout_blind_eval.json").write_text(
        json.dumps(
            {
                "status": "ready",
                "summary": {
                    "blind_against_prior_reports": blind,
                    "reviewed_pr_count": 24,
                    "distinct_repo_count": 20,
                    "distinct_extension_count": 12,
                },
            }
        ),
        encoding="utf-8",
    )
    (docs / "retort_review_adjudication_calibration.json").write_text(
        json.dumps({"status": "ready", "summary": {"pass_rate": 0.98}}),
        encoding="utf-8",
    )
    (docs / "retort_pr_failure_rollback_replay.json").write_text(
        json.dumps(
            {
                "status": "ready",
                "summary": {
                    "all_failures_rolled_back": True,
                    "rollback_verified_count": 3,
                },
            }
        ),
        encoding="utf-8",
    )
