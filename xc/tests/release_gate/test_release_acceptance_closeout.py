"""Fail-closed release acceptance; all remote calls are mocked."""

from __future__ import annotations

import argparse
import hashlib
import json
import importlib.util
from pathlib import Path

import pytest

FHD = Path(__file__).resolve().parents[2]
SCRIPT = FHD / "scripts/dev/release_acceptance_closeout.py"
SHA = "a" * 40


def load():
    spec = importlib.util.spec_from_file_location("release_acceptance_closeout", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def config(issues=None):
    return {
        "schema": "xcagi.download_release.public/v1",
        "download_version": "1.0.0.7",
        "version_lock": "1.0.0.7",
        "release_ready": True,
        "git_sha": SHA,
        "release_id": f"xcagi-1.0.0.7-{SHA}",
        "linked_issues": [42] if issues is None else issues,
    }


def receipt(verdict="accepted"):
    return {
        "version": "1.0.0.7",
        "build_sha": SHA,
        "verdict": verdict,
        "per_platform": {
            "win": {"installed": 1, "failed": 0},
            "mac": {"installed": 1, "failed": 0},
        },
    }


def args():
    return argparse.Namespace(
        release_config="",
        market_base="https://xiu-ci.com",
        market_token="test",
        repo="test/repo",
        token="inert",
        version="",
        channel="stable",
        dry_run=False,
        apply=True,
    )


@pytest.mark.parametrize("token", ["", "  "])
def test_missing_market_permission_stops_before_lookup(monkeypatch, token):
    m, options = load(), args()
    options.market_token = token
    monkeypatch.setattr(m, "_fetch_published_release", lambda *_: pytest.fail("unexpected lookup"))
    assert m.run(options) == 2


@pytest.mark.parametrize(
    "changes",
    [
        {"linked_issues": None},
        {"release_ready": False},
        {"git_sha": "bad"},
        {"release_id": "wrong"},
        {"version_lock": "1.0.0.6"},
    ],
)
def test_missing_or_unpublished_release_never_reads_receipts(monkeypatch, changes):
    m = load()
    data = {**config(), **changes}
    monkeypatch.setattr(m, "_fetch_published_release", lambda _: data)
    monkeypatch.setattr(
        m,
        "_fetch_acceptance",
        lambda *a: pytest.fail("must not fetch acceptance for invalid release"),
    )
    assert m.run(args()) == 1


def test_receipt_mismatched_sha_never_mutates_issue(monkeypatch):
    m = load()
    monkeypatch.setattr(m, "_fetch_published_release", lambda _: config())
    monkeypatch.setattr(m, "_fetch_acceptance", lambda *a: {**receipt(), "build_sha": "b" * 40})
    monkeypatch.setattr(m, "_http", lambda *a: pytest.fail("must not mutate issues"))
    assert m.run(args()) == 1


def test_persistence_failure_prevents_github_mutation(monkeypatch):
    m = load()
    monkeypatch.setattr(m, "_fetch_published_release", lambda _: config())
    monkeypatch.setattr(m, "_fetch_acceptance", lambda *a: receipt())
    monkeypatch.setattr(m, "_ensure_label", lambda *a: None)
    monkeypatch.setattr(m, "_record_verdict_local", lambda *a: False)

    def github(method, url, token, body=None):
        assert method == "GET"
        return {"number": 42, "state": "open", "labels": []}

    monkeypatch.setattr(m, "_http", github)
    assert m.run(args()) == 1


def test_accepted_closes_original_issue_with_existing_label(monkeypatch):
    m = load()
    monkeypatch.setattr(m, "_fetch_published_release", lambda _: config())
    monkeypatch.setattr(m, "_fetch_acceptance", lambda *a: receipt())
    monkeypatch.setattr(m, "_ensure_label", lambda *a: None)
    monkeypatch.setattr(m, "_record_verdict_local", lambda *a: True)
    calls = []

    def github(method, url, token, body=None):
        calls.append((method, url, body))
        if method == "GET":
            return {"number": 42, "state": "open", "labels": [{"name": "customer-accepted"}]}
        if method == "PATCH":
            return {"state": "closed"}
        return {"ok": True}

    monkeypatch.setattr(m, "_http", github)
    assert m.run(args()) == 0
    assert [action[0] for action in calls] == ["GET", "PATCH"]
    assert calls[-1][2] == {"state": "closed", "state_reason": "completed"}


def test_new_acceptance_adds_evidence_and_closes(monkeypatch):
    m = load()
    calls = []

    def github(method, url, token, body=None):
        calls.append((method, body))
        if method == "GET":
            return {"number": 42, "state": "open", "labels": []}
        if method == "PATCH":
            return {"state": "closed"}
        return {"ok": True}

    monkeypatch.setattr(m, "_fetch_published_release", lambda _: config())
    monkeypatch.setattr(m, "_fetch_acceptance", lambda *a: receipt())
    monkeypatch.setattr(m, "_ensure_label", lambda *a: None)
    monkeypatch.setattr(m, "_record_verdict_local", lambda *a: True)
    monkeypatch.setattr(m, "_http", github)
    assert m.run(args()) == 0
    assert [action[0] for action in calls] == ["GET", "POST", "POST", "PATCH"]


def test_rejected_reopens_accepted_issue(monkeypatch):
    m = load()
    calls = []

    def github(method, url, token, body=None):
        calls.append((method, body))
        if method == "GET":
            return {"number": 42, "state": "closed", "labels": [{"name": "customer-accepted"}]}
        if method == "PATCH":
            return {"state": "open"}
        return {"ok": True}

    monkeypatch.setattr(m, "_fetch_published_release", lambda _: config())
    monkeypatch.setattr(m, "_fetch_acceptance", lambda *a: receipt("rejected"))
    monkeypatch.setattr(m, "_ensure_label", lambda *a: None)
    monkeypatch.setattr(m, "_record_verdict_local", lambda *a: True)
    monkeypatch.setattr(m, "_http", github)
    assert m.run(args()) == 0
    assert calls[1] == ("PATCH", {"state": "open"})


def _business_evidence():
    identity = {
        "issue_number": 42,
        "version": "1.0.0.7",
        "build_sha": SHA,
        "tenant_id": "tenant1",
        "customer_id": "customer1",
        "task_id": "task1",
        "run_id": "run1",
    }
    stages = {
        kind: {
            **identity,
            "receipt_id": f"receipt-{kind}",
            "source_sha256": "0" * 64,
            "status": "accepted" if kind == "customer_confirmation" else "verified",
        }
        for kind in (
            "source",
            "approval",
            "execution",
            "database",
            "artifact",
            "independent_reconciliation",
            "customer_confirmation",
        )
    }
    # Schema-only fixture. Production validation requires authorized original
    # bytes, committed DB readbacks and human customer confirmation.
    stages["source"].update(source_kind="authorized_customer_original", synthetic=False)
    stages["approval"]["approved_by"] = "approver1"
    stages["database"].update(
        inventory_committed=True,
        finance_committed=True,
        readback_verified=True,
        inventory_readback_sha256="4" * 64,
        finance_readback_sha256="5" * 64,
    )
    stages["artifact"].update(format="xlsx", download_hash_verified=True)
    stages["independent_reconciliation"]["reconciliation_sha256"] = "6" * 64
    stages["approval"]["approved_action_sha256"] = "2" * 64
    stages["execution"].update(approved_action_sha256="2" * 64, executed_by="worker1")
    stages["artifact"]["artifact_sha256"] = "1" * 64
    stages["customer_confirmation"].update(
        artifact_sha256="1" * 64,
        confirmed_by="customer1",
        confirmed_at="2026-11-25T12:00:00Z",
    )
    stages["independent_reconciliation"].update(
        verifier_id="readback1",
        original_to_database=True,
        database_to_artifact=True,
        inventory_and_accounting=True,
        approval_scope=True,
    )
    duties = {}
    for i, (role, field) in enumerate((("approval", "approved_by"), ("execution", "executed_by"),
                                       ("independent_reconciliation", "verifier_id"))):
        stage = stages[role]
        duties[role] = dict(actor_id=stage[field], duty=role, **identity,
            receipt_id=stage["receipt_id"], grant_id=f"grant-{i}", tool_call_id=f"call-{i}",
            authorization="granted", result="succeeded", action_sha256="2"*64,
            valid_from="2026-11-25T09:00:00Z", valid_until="2026-11-25T12:00:00Z",
            performed_at=f"2026-11-25T10:0{i}:00Z",
            stage_sha256=hashlib.sha256(json.dumps(stage, sort_keys=True, ensure_ascii=False,
                                                  separators=(",", ":")).encode()).hexdigest())
    binding = dict(step_id="step1", tool_id="fixture", action="commit")
    duties["execution"]["params_sha256"] = "8"*64
    grant = dict(**binding, approved_by="approver1", grant_id="grant-0", params_sha256="8"*64)
    call = dict(**binding, call_id="call-1", status="completed", metadata={"verification": {"accepted": True}})
    return {
        **identity, "duty_receipts": duties,
        "host_run": dict(**identity, status="completed",
                         metadata={"approval_receipt": grant}, tool_calls=[call]),
        "source_sha256": "0" * 64,
        "artifact_sha256": "1" * 64,
        "status": "accepted",
        "stages": stages,
    }


def test_installer_pass_does_not_close_business_work_order(monkeypatch):
    m = load()
    issue = {"number": 42, "state": "open", "labels": [{"name": "business-acceptance-required"}]}
    events = []

    def github(method, _url, _token, body=None):
        events.append((method, body))
        assert method == "GET", "business proof missing, do not mutate the issue"
        return issue

    monkeypatch.setattr(m, "_fetch_published_release", lambda _: config())
    monkeypatch.setattr(m, "_fetch_acceptance", lambda *a: receipt())
    monkeypatch.setattr(m, "_ensure_label", lambda *a: None)
    monkeypatch.setattr(m, "_record_verdict_local", lambda *a: pytest.fail("no receipt"))
    monkeypatch.setattr(m, "_http", github)
    assert m.run(args()) == 1
    assert events == [("GET", None)]


@pytest.mark.parametrize(
    "drift",
    [
        "source",
        "approval",
        "execution",
        "database",
        "artifact",
        "independent_reconciliation",
        "customer_confirmation",
        "foreign_tenant",
        "other_artifact",
        "self_verified", "approver_verified", "blank_verifier", "padded_executor",
        "wrong_amounts",
        "synthetic_source",
        "missing_source_kind",
        "missing_approver",
        "self_approved",
        "inventory_not_committed",
        "finance_not_committed",
        "database_readback_missing",
        "inventory_readback_missing",
        "finance_readback_missing",
        "not_xlsx",
        "download_unverified",
        "self_confirmed",
        "reconciliation_digest_missing",
        "wrong_release_header",
        "wrong_sha_header",
        "duplicate_receipt",
        "nonstring_receipt",
        "missing_executor",
    ],
)
def test_business_receipts_fail_closed_on_missing_or_mismatched_stage(drift):
    m = load()
    issue = {"number": 42, "labels": [{"name": "business-acceptance-required"}]}
    record = _business_evidence()
    if drift == "foreign_tenant":
        record["stages"]["approval"]["tenant_id"] = "other"
    elif drift == "other_artifact":
        record["stages"]["customer_confirmation"]["artifact_sha256"] = "3" * 64
    elif drift in {"self_verified", "approver_verified", "blank_verifier", "padded_executor"}:
        record["stages"]["independent_reconciliation"]["verifier_id"] = {
            "approver_verified": "approver1", "blank_verifier": "  ",
            "self_verified": "worker1", "padded_executor": " worker1 ",
        }[drift]
    elif drift == "wrong_amounts":
        record["stages"]["independent_reconciliation"]["inventory_and_accounting"] = False
    elif drift == "synthetic_source":
        record["stages"]["source"]["synthetic"] = True
    elif drift == "missing_source_kind":
        record["stages"]["source"].pop("source_kind")
    elif drift == "missing_approver":
        record["stages"]["approval"].pop("approved_by")
    elif drift == "self_approved":
        record["stages"]["approval"]["approved_by"] = "worker1"
    elif drift == "inventory_not_committed":
        record["stages"]["database"]["inventory_committed"] = False
    elif drift == "finance_not_committed":
        record["stages"]["database"]["finance_committed"] = False
    elif drift == "database_readback_missing":
        record["stages"]["database"]["readback_verified"] = False
    elif drift == "inventory_readback_missing":
        record["stages"]["database"].pop("inventory_readback_sha256")
    elif drift == "finance_readback_missing":
        record["stages"]["database"].pop("finance_readback_sha256")
    elif drift == "not_xlsx":
        record["stages"]["artifact"]["format"] = "csv"
    elif drift == "download_unverified":
        record["stages"]["artifact"]["download_hash_verified"] = False
    elif drift == "self_confirmed":
        record["stages"]["customer_confirmation"]["confirmed_by"] = "worker1"
    elif drift == "reconciliation_digest_missing":
        record["stages"]["independent_reconciliation"].pop("reconciliation_sha256")
    elif drift == "wrong_release_header":
        record["version"] = "1.0.0.6"
    elif drift == "wrong_sha_header":
        record["build_sha"] = "c" * 40
    elif drift == "duplicate_receipt":
        record["stages"]["execution"]["receipt_id"] = record["stages"]["approval"]["receipt_id"]
    elif drift == "nonstring_receipt":
        record["stages"]["execution"]["receipt_id"] = 12345
    elif drift == "missing_executor":
        record["stages"]["execution"].pop("executed_by")
    else:
        record["stages"].pop(drift)
    assert not m._business_receipts_complete(
        issue, {"business_receipts": {"42": record}}, "1.0.0.7", SHA
    )


@pytest.mark.parametrize("role", ["approval", "execution", "independent_reconciliation"])
@pytest.mark.parametrize("key,value", [
    ("authorization", "revoked"), ("stage_sha256", "0"*64), ("result", "pending"),
    ("valid_until", "2026-11-25T10:00:00Z"), ("tool_call_id", ""), ("actor_id", "other"),
])
def test_independent_role_readback(role, key, value):
    record = _business_evidence()
    record["duty_receipts"][role][key] = value
    issue = {"number": 42, "labels": [{"name": "business-acceptance-required"}]}
    assert not load()._business_receipts_complete(issue, {"business_receipts": {"42": record}}, "1.0.0.7", SHA)


@pytest.mark.parametrize("damage", ["missing", "grant", "step", "result", "duplicate"])
def test_original_host_run_required(damage):
    record = _business_evidence()
    run = record["host_run"]
    call = run["tool_calls"][0]
    if damage == "missing":
        del record["host_run"]
    elif damage == "grant":
        run["metadata"]["approval_receipt"]["grant_id"] = "foreign"
    elif damage == "step":
        call["step_id"] = "another-step"
    elif damage == "result":
        call["metadata"]["verification"]["accepted"] = False
    else:
        run["tool_calls"].append(call)
    issue = {"number": 42, "labels": [{"name": "business-acceptance-required"}]}
    assert not load()._business_receipts_complete(issue, {"business_receipts": {"42": record}}, "1.0.0.7", SHA)


def test_complete_business_identity_contract_is_distinct_from_installer_status():
    m = load()
    issue = {"number": 42, "labels": [{"name": "business-acceptance-required"}]}
    assert m._business_receipts_complete(
        issue, {"business_receipts": {"42": _business_evidence()}}, "1.0.0.7", SHA
    )


def test_business_verdict_persistence_stores_only_bound_receipt_digest(monkeypatch):
    import hashlib
    import json

    m = load()
    business = _business_evidence()
    acceptance = {**receipt(), "business_receipts": {"42": business}}
    captured = []

    def persist(method, _url, _token, body=None):
        captured.append((method, body))
        return {"ok": True}

    monkeypatch.setattr(m, "_http", persist)
    assert m._record_verdict_local(
        "https://xiu-ci.com", "test", 42, "1.0.0.7", "accepted", acceptance
    )
    assert len(captured) == 1 and captured[0][0] == "POST"
    payload = captured[0][1]
    expected = hashlib.sha256(
        json.dumps(business, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    assert payload["evidence"]["business_receipt_sha256"] == expected
    assert "business_receipts" not in payload["evidence"]
    assert "customer_id" not in payload["evidence"]


def test_public_failure_comment_excludes_raw_customer_identifiers(monkeypatch):
    m = load()
    payload = receipt("rejected")
    payload["failures"] = [{"installation_id": "private-device-uuid", "platform": "win",
                            "error": "private sql and user information"}]
    comments = []

    def github(method, url, token, body=None):
        if url.endswith("/comments"):
            comments.append(body["body"])
        return {"ok": True}

    monkeypatch.setattr(m, "_http", github)
    assert m._reopen_issue("test/repo", "inert", {"number": 42, "state": "open"}, payload)
    assert len(comments) == 1
    assert "private-device-uuid" not in comments[0]
    assert "private sql" not in comments[0]
    assert "win: installed=1" in comments[0]


def test_authenticated_request_refuses_insecure_origin_and_redirect():
    m = load()
    assert m._http("GET", "http://example.invalid", "inert") == {
        "_error": "invalid_authenticated_origin"
    }
    assert m._NoRedirect().redirect_request(None, None, 302, "redirect", {},
                                            "https://example.invalid") is None


def test_root_scheduled_reconciliation_preserves_manual_dry_run_and_inputs(tmp_path):
    import os
    import subprocess
    import yaml

    workflow = yaml.safe_load(
        (FHD.parent / ".github/workflows/release-acceptance-closeout.yml").read_text()
    )
    events = workflow.get("on", workflow.get(True))
    assert events["schedule"]
    assert events["workflow_dispatch"]["inputs"]["dry_run"]["default"] is True
    assert workflow["permissions"] == {"contents": "read"}
    assert not any("TOKEN" in k for k in workflow["env"])
    for name, key, mode in (("readback", "MARKET_ACCEPTANCE_READ_TOKEN", "--dry-run"),
                            ("closeout", "MARKET_ADMIN_TOKEN", "--apply")):
        job = workflow["jobs"][name]
        read = name == "readback"
        assert ("toJSON(inputs.dry_run) == 'true'" if read else "toJSON(inputs.dry_run) == 'false'") in job["if"]
        assert ("schedule" in job["if"]) == (not read)
        assert all(s in job["if"] for s in ("42433422/XCagi", "1484367460", "refs/heads/main"))
        assert job.get("permissions", workflow["permissions"]).get("issues") == (None if read else "write")
        assert job["steps"][0]["with"] == {"ref": "${{ github.sha }}", "persist-credentials": False}
        step = job["steps"][-1]
        assert step["working-directory"] == "xc"
        assert set(step["env"]) == ({key} if read else {key, "GITHUB_TOKEN"})
        assert step["env"][key] == "${{ secrets." + key + " }}"
        for token in ("", "fixture"):
            env = dict(PATH=os.defpath, MARKET_BASE="https://market.invalid", RELEASE_VERSION="1.0.0.7",
                       RELEASE_CHANNEL="stable", **{key: token})
            result = subprocess.run(["bash", "-c", 'python() { printf "%s\\n" "$@"; };\n' + step["run"]],
                                    cwd=tmp_path, capture_output=True, text=True, env=env)
            if token:
                assert result.returncode == 0 and mode in result.stdout.splitlines()
                assert "--version=1.0.0.7" in result.stdout.splitlines()
            else:
                assert result.returncode != 0 and key in result.stderr and not result.stdout


def test_invalid_workflow_version_stops_before_request(monkeypatch):
    import sys
    m = load()
    monkeypatch.setattr(sys, "argv", ["cli", "--apply", "--version=1.0.0.7; exit 0"])
    monkeypatch.setattr(m, "run", lambda *_: pytest.fail("unexpected lookup"))
    with pytest.raises(SystemExit, match="2"):
        m.main()


@pytest.mark.parametrize("verdict,code", [("accepted", 0), ("pending", 0), ("rejected", 1)])
def test_unlinked_release_still_reads_real_device_verdict_without_issue_writes(monkeypatch, verdict, code):
    m = load()
    monkeypatch.setattr(m, "_fetch_published_release", lambda _: config([]))
    calls = []

    def readback(base, token, version, channel, sha):
        calls.append((version, channel, sha))
        return receipt(verdict)

    monkeypatch.setattr(m, "_fetch_acceptance", readback)
    monkeypatch.setattr(m, "_http", lambda *a: pytest.fail("no linked issue"))
    monkeypatch.setattr(m, "_record_verdict_local", lambda *a: pytest.fail("no linked issue"))
    assert m.run(args()) == code
    assert calls == [("1.0.0.7", "stable", SHA)]


def test_native_soak_aggregator_resolves_current_repository_path():
    import yaml

    workflow = yaml.safe_load((FHD.parent / ".github/workflows/fhd-desktop-soak.yml").read_text())
    jobs = workflow["jobs"]
    verify = next(step for step in jobs["aggregate"]["steps"]
                  if "verify_desktop_soak.py" in step.get("run", ""))
    assert verify["working-directory"] == "xc"
    assert (FHD / "scripts/release/verify_desktop_soak.py").is_file()
    for job in jobs.values():
        for step in job["steps"]:
            if "retention-days" in step.get("with", {}):
                assert step["with"]["retention-days"] <= 90

@pytest.mark.parametrize("location", ["record", "stage", "host", "duty"])
def test_foreign_issue_cannot_supply_closeout_evidence(location):
    record = _business_evidence()
    rows = dict(record=record, stage=record["stages"]["database"], host=record["host_run"],
                duty=record["duty_receipts"]["execution"])
    rows[location]["issue_number"] += 1
    issue = {"number": 42, "labels": [{"name": "business-acceptance-required"}]}
    assert not load()._business_receipts_complete(issue, {"business_receipts": {"42": record}}, "1.0.0.7", SHA)


@pytest.mark.parametrize("read_token,code", [("", 2), ("fixture-read", 0)])
def test_dry_run_uses_only_read_scope(monkeypatch, read_token, code):
    import sys

    m = load()
    monkeypatch.setenv("MARKET_ADMIN_TOKEN", "fixture-write")
    monkeypatch.setenv("MARKET_ACCEPTANCE_READ_TOKEN", read_token)
    monkeypatch.setattr(sys, "argv", ["cli", "--dry-run", "--repo=test/repo", "--market-base=https://fixture.invalid"])
    monkeypatch.setattr(m, "_fetch_published_release", lambda _: config())
    calls = []
    def read(method, url, token):
        calls.append((method, token))
        assert "/receipts/acceptance?" in url and SHA in url
        return receipt()
    monkeypatch.setattr(m, "_http", read)
    with pytest.raises(SystemExit) as result:
        m.main()
    assert result.value.code == code
    assert calls == ([("GET", read_token)] if read_token else [])
