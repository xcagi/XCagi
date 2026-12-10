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


def test_lite_snapshot_distinguishes_optional_and_required_failures(monkeypatch):
    from fastapi import FastAPI

    from app.runtime_integrity import record_runtime_component, runtime_integrity_snapshot

    monkeypatch.setattr("app.runtime_integrity._active_process_issues", lambda: {})
    app = FastAPI()
    for name in ("industry_mod:PRIVATE", "industry_mod:PRIVATE2", "ai_action_audit"):
        record_runtime_component(app, name, ok=False, detail="PRIVATE")
    record_runtime_component(app, "employee_scheduler", ok=True)

    def read():
        raw = json.dumps({"runtime": runtime_integrity_snapshot(app)}).encode()
        result = receipt(raw, SHA, "verified")
        assert "PRIVATE" not in json.dumps(result)
        return result

    degraded = read()
    assert degraded["runtime"] == "degraded"
    assert degraded["failure_groups"] == {"required": [], "optional": ["audit", "mods"]}
    record_runtime_component(app, "employee_runtime", ok=False, required=True, detail="PRIVATE")
    blocked = read()
    assert blocked["runtime"] == "unhealthy"
    assert blocked["failure_groups"]["required"] == ["employee"]
    assert blocked["required_blockers_present"] is True


@pytest.mark.parametrize(
    "failures",
    [
        None,
        {},
        [None],
        [{}],
        [{"component": "PRIVATE", "required": 0, "ok": False}],
        [{"component": "PRIVATE", "required": False, "ok": 0}],
        [{"component": [], "required": True, "ok": False}],
    ],
)
def test_missing_or_malformed_failure_evidence_is_unknown(failures):
    raw = json.dumps({"runtime": {"status": "degraded", "failures": failures}}).encode()
    assert receipt(raw, SHA, "verified")["failure_groups"] is None
    assert receipt(b"", SHA, "apply_failed")["failure_groups"] is None


def test_groups_are_bounded_and_never_echo_dynamic_details():
    def read(names):
        failures = [
            {"component": name, "ok": False, "required": False, "detail": "PRIVATE"}
            for name in names
        ]
        return receipt(json.dumps({"runtime": {"failures": failures}}).encode(), SHA, "verified")

    assert read([])["failure_groups"] == {"required": [], "optional": []}
    result = read(
        ["route:PRIVATE", "employee_memory.short_recall", "deferred_relay"]
        + [f"PRIVATE_{i}" for i in range(500)]
    )
    assert result["failure_groups"]["optional"] == ["memory", "other", "relay", "routes"]
    assert "PRIVATE" not in json.dumps(result)


@pytest.mark.parametrize(
    "raw",
    [
        b'{"status":"healthy","ignored":NaN}',
        b'{"status":"healthy","runtime":{"blockers":[Infinity]}}',
        b'{"status":"healthy","runtime":{"components":{"employee_scheduler":{"ok":true,"extra":-Infinity}}}}',
        b'{"status":"unhealthy","status":"healthy"}',
        b'{"runtime":{"status":"unhealthy","status":"healthy"}}',
        b'{"runtime":{"components":{"employee_scheduler":{"ok":false,"ok":true}}}}',
        b'{"runtime":{"blockers":[{"x":1}],"blockers":[]}}',
        b'{"build":{"git_sha":"bad","git_sha":"' + SHA.encode() + b'"} }',
        b'{"status":"unhealthy","statu\\u0073":"healthy"}',
    ],
)
def test_ambiguous_probe_is_not_observed(raw):
    result = receipt(raw, SHA, "verified")
    assert result["probe"] == "invalid_payload"
    assert result["health"] == result["runtime"] == "unknown"
    assert result["dispatcher"] == result["scheduler"] == "unknown"
    assert result["observed_sha"] is result["sha_match"] is None
    assert result["required_blockers_present"] is result["failure_groups"] is None
