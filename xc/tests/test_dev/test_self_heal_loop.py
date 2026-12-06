import json
import subprocess
import sys
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.test_dev.test_customer_retest import fake_app as fake_app

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts/dev"))
import self_heal_loop as loop

BASE = {
    "wo": "WO-123456789abc",
    "stage": "repro_red",
    "cmd": "pytest -q tests/test_regression.py",
    "cwd": "",
    "timeout": 10,
    "expected_signature": "expected failure signature",
    "note": "",
    "artifact_sha256": "",
    "release_sha": "",
}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    receipts = {"diagnosis": {"gate_status": "DIAGNOSED"}}
    monkeypatch.setattr(loop, "_LOOP_DIR", tmp_path)
    monkeypatch.setattr(loop, "gate_receipts", lambda _: receipts)
    monkeypatch.setattr(loop, "record_gate", lambda *_, **__: {"ok": True})
    return receipts


def args(**changes):
    return Namespace(**(BASE | changes))


@pytest.mark.parametrize("output", ["other", "expected failure signature"])
def test_red_requires_signature(setup, output):
    with patch.object(
        loop.subprocess, "run", return_value=subprocess.CompletedProcess("pytest", 1, output, "")
    ):
        assert loop.cmd_run(args()) == (output != "expected failure signature")


def test_green_repeats_red_command_and_directory(setup):
    setup["repro"] = {
        "gate_status": "RED",
        "evidence": {"command": BASE["cmd"], "cwd": str(loop._FHD_ROOT)},
    }
    with (
        patch.object(loop.subprocess, "run") as run,
        pytest.raises(SystemExit, match="相同的命令和工作目录"),
    ):
        loop.cmd_run(args(stage="fix_green", expected_signature="", cmd="pytest -q other.py"))
    run.assert_not_called()


def test_retest_rejects_foreign_spec_before_running(setup, tmp_path):
    setup["release"] = {"gate_status": "RELEASED"}
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"wo_id": "WO-foreign", "dedup_key": "other"}))
    with patch.object(loop.subprocess, "run") as run, pytest.raises(SystemExit, match="工单"):
        loop.cmd_retest(args(spec=spec, base_url="http://localhost", expect_version="", issue_comment=""))
    run.assert_not_called()


@pytest.mark.parametrize("status, expected", [(200, "closed"), (404, "reopened")])
def test_retest_uses_its_own_child_receipt(setup, tmp_path, monkeypatch, fake_app, status, expected):
    setup["release"] = {"gate_status": "RELEASED"}
    url, server = fake_app
    monkeypatch.setattr(server.RequestHandlerClass, "retest_status", status)
    monkeypatch.setenv("WORK_ORDER_RETEST_DIR", str(tmp_path))
    dedup_key = "retest-key"
    wo = loop.derive_wo_id(dedup_key)
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps(
        {"wo_id": wo, "dedup_key": dedup_key, "scenario": {"retest_url": "/mods/faulty/page"}}
    ))
    states = []
    monkeypatch.setattr(loop, "_advance", lambda _, state: states.append(state))
    request = args(wo=wo, spec=spec, base_url=url, expect_version="1.0.0.4", issue_comment="")
    assert loop.cmd_retest(request) == (0 if status == 200 else 2)
    assert states == ["verifying", expected]
    record = json.loads((tmp_path / f"customer_retest-{wo}.json").read_bytes())
    evidence = record["evidence"]
    path = Path(evidence["receipt"])
    assert path.name == f"attempt-{evidence['attempt_id']}.json"
    assert loop._sha256_bytes(path.read_bytes()) == evidence["customer_receipt_sha256"]
    states.clear()
    with patch.object(loop.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
        assert loop.cmd_retest(request) == 1
    assert states == []
    assert json.loads((tmp_path / f"customer_retest-{wo}.json").read_bytes())["status"] == "UNKNOWN"
