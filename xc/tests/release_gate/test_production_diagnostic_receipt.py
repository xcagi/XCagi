"""Ensure deployment diagnostics never expose raw production fields."""

import json

import pytest

from scripts.deploy.lib.production_diagnostic_receipt import MAX_PAYLOAD, receipt

SHA = "a" * 40


def test_only_allowlisted_values():
    payload = {
        "build": {"git_sha": SHA, "token": "PRIVATE"},
        "status": "healthy",
        "runtime": {
            "status": "degraded",
            "blockers": [{"detail": "PRIVATE"}],
            "components": {
                "agent_task_dispatcher": {"ok": True, "detail": "PRIVATE"},
                "employee_scheduler": {"ok": False},
            },
        },
        "logs": "PRIVATE",
    }
    result = receipt(json.dumps(payload).encode(), SHA, "verify_failed")
    assert result["sha_match"] is True
    assert result["dispatcher"] == "ready"
    assert result["scheduler"] == "not_ready"
    assert result["required_blockers_present"] is True
    assert result["model_settlement"] == "not_observed"
    assert result["sse"] == "not_observed"
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize(
    "raw,probe",
    [
        (b"", "unavailable"),
        (b"bad", "invalid_payload"),
        (b"[]", "invalid_payload"),
        (b" " * (MAX_PAYLOAD + 1), "invalid_payload"),
    ],
)
def test_missing_or_invalid_probe(raw, probe):
    result = receipt(raw, SHA, "apply_failed")
    assert result["probe"] == probe
    assert result["observed_sha"] is None
    assert result["sha_match"] is None
    assert result["dispatcher"] == "unknown"
    assert result["required_blockers_present"] is None


def test_wrong_sha_and_untrusted_types():
    payload = {
        "build": {"git_sha": "b" * 40},
        "status": ["PRIVATE"],
        "runtime": {
            "status": {"token": "PRIVATE"},
            "blockers": "PRIVATE",
            "components": {"agent_task_dispatcher": {"ok": 1}},
        },
    }
    result = receipt(json.dumps(payload).encode(), SHA, "verify_failed")
    assert result["sha_match"] is False
    assert result["health"] == result["runtime"] == "unknown"
    assert result["dispatcher"] == "unknown"
    assert "PRIVATE" not in json.dumps(result)
