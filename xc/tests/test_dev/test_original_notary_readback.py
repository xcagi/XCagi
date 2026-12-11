"""Original notarization recovery must never turn a timeout into resubmission."""

import base64
import importlib.util
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "original_notary", ROOT / "scripts/package/read_original_notary.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def origin():
    run = {
        "id": MODULE.ORIGINAL_RUN,
        "head_sha": MODULE.ORIGINAL_SHA,
        "repository": {"id": MODULE.REPO_ID},
        "head_repository": {"id": MODULE.REPO_ID},
        "event": "workflow_dispatch",
        "path": ".github/workflows/build-all-packages.yml",
    }
    job = {
        "id": MODULE.ORIGINAL_JOB,
        "run_id": MODULE.ORIGINAL_RUN,
        "name": "macOS x64",
        "status": "completed",
    }
    log = f"https://appstoreconnect.apple.com/notary/v2/submissions/{MODULE.SUBMISSION}/log"
    return run, job, log


@pytest.mark.parametrize("change", ["fork", "source", "job", "missing", "ambiguous"])
def test_rejects_unverified_original_identity(change):
    run, job, log = origin()
    if change == "fork":
        run["head_repository"]["id"] = 1
    elif change == "source":
        run["head_sha"] = "a" * 40
    elif change == "job":
        job["run_id"] += 1
    elif change == "missing":
        log = MODULE.SUBMISSION
    else:
        log += " " + log.replace(MODULE.SUBMISSION, "a" * 36)
    with pytest.raises(ValueError):
        MODULE.verify_origin(run, job, log)


@pytest.mark.parametrize("status", ["Accepted", "Invalid", "Rejected", "In Progress"])
@pytest.mark.parametrize("key_format", ["plain", "trailing-lf", "wrapped-crlf", "spaces-tabs"])
def test_queries_only_original_id_and_cleans_key(monkeypatch, status, key_format):
    proof = MODULE.verify_origin(*origin())
    raw = b"-----BEGIN " + b"PRIVATE KEY-----\nsynthetic-only\n"
    encoded = base64.b64encode(raw).decode()
    if key_format == "trailing-lf":
        encoded += "\n"
    elif key_format == "wrapped-crlf":
        encoded = "\r\n".join((encoded[:16], encoded[16:]))
    elif key_format == "spaces-tabs":
        encoded = encoded[:20] + " \t" + encoded[20:]
    for name, value in zip(
        MODULE.APPLE_ENV,
        (
            "KEYID12345",
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            encoded,
        ),
    ):
        monkeypatch.setenv(name, value)
    for name, value in {
        "GH_TOKEN": "synthetic-gh",
        "GITHUB_TOKEN": "synthetic-other",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_RUN_ID": "1",
        "GITHUB_RUN_ATTEMPT": "2",
    }.items():
        monkeypatch.setenv(name, value)
    keys = []

    def native(command, **kwargs):
        assert command[:4] == ["xcrun", "notarytool", "info", MODULE.SUBMISSION]
        assert kwargs["timeout"] == 120
        assert not {*MODULE.APPLE_ENV, "GH_TOKEN", "GITHUB_TOKEN"} & kwargs["env"].keys()
        key = Path(command[command.index("--key") + 1])
        keys.append(key)
        assert key.read_bytes() == raw
        assert key.stat().st_mode & 0o777 == 0o600
        assert key.parent.stat().st_mode & 0o777 == 0o700
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps(
                {
                    "id": MODULE.SUBMISSION,
                    "status": status,
                    "private_url": "https://synthetic.invalid/never-publish",
                }
            ).encode(),
        )

    monkeypatch.setattr(MODULE.subprocess, "run", native)
    receipt = MODULE.query(proof)
    assert receipt["status"] == status
    assert receipt["query_only"] and not receipt["release_accepted"]
    assert not receipt["artifact_recovered"] and "private_url" not in receipt
    assert keys and all(not key.exists() for key in keys)


@pytest.mark.parametrize("damage", ["invalid-symbol", "bad-padding"])
def test_malformed_base64_never_reaches_native_query(monkeypatch, damage):
    proof = MODULE.verify_origin(*origin())
    raw = b"-----BEGIN " + b"PRIVATE KEY-----\nsynthetic-only\n"
    encoded = base64.b64encode(raw).decode()
    if damage == "invalid-symbol":
        encoded = encoded[:20] + "!" + encoded[20:]
    else:
        encoded = encoded.rstrip("=")
    for name, value in zip(
        MODULE.APPLE_ENV,
        ("KEYID12345", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", encoded + "\n"),
    ):
        monkeypatch.setenv(name, value)

    def unexpected_native(*args, **kwargs):
        pytest.fail("Invalid base64 must not reach notarytool")

    monkeypatch.setattr(MODULE.subprocess, "run", unexpected_native)
    with pytest.raises(ValueError):
        MODULE.query(proof)


def test_identity_mismatch_stops_before_credential_use(monkeypatch):
    monkeypatch.delenv(MODULE.APPLE_ENV[0], raising=False)
    with pytest.raises(ValueError, match="provenance"):
        MODULE.query({})


@pytest.mark.parametrize("failure", ["timeout", "exit", "wrong-id", "unknown-status"])
def test_failure_cleans_private_key_without_fabricating_receipt(monkeypatch, failure):
    proof = MODULE.verify_origin(*origin())
    for name, value in zip(
        MODULE.APPLE_ENV,
        (
            "KEYID12345",
            "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee",
            base64.b64encode(b"-----BEGIN " + b"PRIVATE KEY-----\nsynthetic-only\n").decode(),
        ),
    ):
        monkeypatch.setenv(name, value)
    keys = []

    def native(command, **kwargs):
        keys.append(Path(command[command.index("--key") + 1]))
        if failure == "timeout":
            raise MODULE.subprocess.TimeoutExpired(command, 120)
        return SimpleNamespace(
            returncode=int(failure == "exit"),
            stdout=json.dumps(
                {
                    "id": "different" if failure == "wrong-id" else MODULE.SUBMISSION,
                    "status": "unknown" if failure == "unknown-status" else "Accepted",
                }
            ).encode(),
        )

    monkeypatch.setattr(MODULE.subprocess, "run", native)
    with pytest.raises((ValueError, MODULE.subprocess.TimeoutExpired)):
        MODULE.query(proof)
    assert keys and all(not key.exists() for key in keys)


def test_workflow_is_main_read_only_and_separates_credentials():
    path = ROOT.parent / ".github/workflows/macos-original-notary-readback.yml"
    workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
    assert set(workflow["on"]) == {"workflow_dispatch"}
    assert workflow["permissions"] == {"contents": "read", "actions": "read"}
    job = workflow["jobs"]["readback"]
    assert "refs/heads/main" in job["if"] and str(MODULE.REPO_ID) in job["if"]
    steps = job["steps"]
    query = next(step for step in steps if MODULE.APPLE_ENV[0] in step.get("env", {}))
    assert query["run"].split()[2] == "query"
    assert sum(bool(set(MODULE.APPLE_ENV) & step.get("env", {}).keys()) for step in steps) == 1
    assert "GH_TOKEN" not in query["env"]
    upload = next(step for step in steps if "upload-artifact@" in step.get("uses", ""))
    assert upload["with"]["path"] == "${{ runner.temp }}/original-notary-status.json"
    assert "submit" not in query["run"] and "stapler" not in query["run"]
