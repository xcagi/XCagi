import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    "metadata,expected",
    [
        ({}, 0),
        ({"xiaox_runtime": {"model_requests": {"x": {"state": "unknown", "usage": {}}}}}, 0),
        ({"xiaox_runtime": {"model_requests": {"x": {"state": "failed", "usage": {}}}}}, 0),
        ({"xiaox_runtime": {"model_requests": {"x": {"state": "completed"}}}}, 0),
        (
            {
                "xiaox_runtime": {
                    "model_requests": {"x": {"state": "completed", "usage": {"total_tokens": 20}}}
                }
            },
            1,
        ),
    ],
)
def test_response_evidence_requires_settled_original_runtime_request(metadata, expected):
    spec = importlib.util.spec_from_file_location(
        "trial_runner", ROOT / "tests/benchmarks/task_success_runner.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module._completed_model_requests(metadata) == expected


@pytest.mark.parametrize("job_name", ["acceptance", "task-holdout"])
def test_workflow_preserves_raw_evidence_and_uses_one_verification_gate(job_name):
    workflow_path = ROOT / ".github/workflows/intent-benchmark.yml"
    job = yaml.safe_load(workflow_path.read_text())["jobs"][job_name]
    steps = job["steps"]
    holdout = job_name == "task-holdout"
    verifier_id = "holdout_evidence" if holdout else "acceptance_evidence"
    runner = next(s for s in steps if "tests/benchmarks/test_task_success.py" in s.get("run", ""))
    verifier = next(s for s in steps if s.get("id") == verifier_id)
    runner_env = {**job.get("env", {}), **runner.get("env", {})}
    verifier_env = {**job.get("env", {}), **verifier.get("env", {})}
    assert runner_env["TASK_BENCHMARK_TRIALS"] == "3"
    assert runner_env["TASK_BENCHMARK_MODE"] == ("observe" if holdout else "gate")
    assert runner_env["XCAGI_SKIP_INTENT_LLM"] in {"", "0"}
    assert not runner.get("continue-on-error") and not verifier.get("continue-on-error")
    command = next(line for line in verifier["run"].splitlines() if line.startswith("python "))
    expected = ["python", "scripts/dev/verify_task_benchmark_evidence.py", "--set"]
    if holdout:
        assert runner_env["TASK_BENCHMARK_HOLDOUT_MIN_PASS"] == "0"
        expected += ["holdout"]
    else:
        assert (
            runner_env["TASK_BENCHMARK_MIN_PASS"]
            == verifier_env["TASK_BENCHMARK_MIN_PASS"]
            == "0.4"
        )
        expected += ["golden", "--minimum", "$TASK_BENCHMARK_MIN_PASS"]
    assert shlex.split(command) == expected

    commit = next(s for s in steps if "git commit" in s.get("run", ""))
    condition = f"steps.{verifier_id}.outcome == 'success'"
    assert commit["if"] == (
        f"steps.creds.outputs.available == 'true' && {condition}" if holdout else condition
    )
    assert steps.index(runner) < steps.index(verifier) < steps.index(commit)
    assert not commit.get("continue-on-error")
    report = "task_holdout_report.json" if holdout else "task_benchmark_report.json"
    marker = "task_holdout_run_mode.json" if holdout else "benchmark_run_mode.json"
    assert report in commit["run"] and marker in commit["run"]
    assert 'cp "test_reports/$f" "metrics/$f"' in commit["run"]
    artifact = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    paths = artifact["with"]["path"].splitlines()
    assert {
        f"xc/test_reports/{report}",
        f"xc/test_reports/{marker}",
        "xc/test_reports/task_benchmark_trial_*.jsonl",
    } <= set(paths)
    assert artifact["with"]["if-no-files-found"] == "error"


@pytest.fixture
def protected_holdout_steps():
    path = ROOT.parent / ".github/workflows/task-holdout-real-model.yml"
    workflow = yaml.safe_load(path.read_text())
    return workflow["jobs"]["original-model-holdout"]["steps"]


def test_protected_run_qualifies_then_executes_before_verifying(protected_holdout_steps):
    steps = protected_holdout_steps
    qualify = next(s for s in steps if s.get("id") == "qualify")
    runner = next(s for s in steps if "tests/benchmarks/test_task_success.py" in s.get("run", ""))
    verifier = next(s for s in steps if s.get("id") == "verify")
    assert steps.index(qualify) < steps.index(runner) < steps.index(verifier)
    for step in (qualify, runner, verifier):
        assert step.get("if", "success()") == "success()"
        assert not step.get("continue-on-error")
    assert "--junitxml=test_reports/holdout-13x3-junit.xml" in runner["run"]
    assert shlex.split(verifier["run"].splitlines()[0]) == [
        "python",
        "scripts/dev/verify_task_benchmark_evidence.py",
        "--set",
        "holdout",
        "--minimum",
        "1.0",
    ]


def test_protected_run_preserves_source_bound_raw_evidence_on_failure(protected_holdout_steps):
    steps = protected_holdout_steps
    verifier = next(s for s in steps if s.get("id") == "verify")
    marker = next(s for s in steps if "holdout_13x3_status.json" in s.get("run", ""))
    upload = next(s for s in steps if s.get("uses", "").startswith("actions/upload-artifact@"))
    assert steps.index(verifier) < steps.index(marker) < steps.index(upload)
    assert marker["env"]["QUALIFICATION"] == "${{ steps.qualify.outcome }}"
    assert marker["env"]["VERIFICATION"] == "${{ steps.verify.outcome }}"
    assert marker["if"] == upload["if"] == "always()"
    assert not upload.get("continue-on-error")
    assert upload["with"]["if-no-files-found"] == "error"
    name = upload["with"]["name"]
    assert all(f"${{{{ github.{key} }}}}" in name for key in ("sha", "run_id", "run_attempt"))
    assert {
        "xc/test_reports/task_holdout_report.json",
        "xc/test_reports/task_holdout_run_mode.json",
        "xc/test_reports/task_benchmark_trial_*.jsonl",
        "xc/test_reports/holdout_13x3_status.json",
        "xc/test_reports/holdout_runtime_preflight.json",
        "xc/test_reports/holdout_runtime_evidence/",
        "xc/test_reports/holdout-13x3-junit.xml",
    } <= set(upload["with"]["path"].splitlines())


@pytest.mark.parametrize(
    "http_status,schema,source_sha,expected",
    [
        (401, "xcmax.runtime-qualification-evidence.v1", "current", "AUTH_BLOCKED"),
        (429, "xcmax.runtime-qualification-evidence.v1", "current", "BLOCKED"),
        (500, "xcmax.runtime-qualification-evidence.v1", "current", "BLOCKED"),
        ("401", "xcmax.runtime-qualification-evidence.v1", "current", "BLOCKED"),
        (401, "unrelated", "current", "BLOCKED"),
        (401, "xcmax.runtime-qualification-evidence.v1", "stale", "BLOCKED"),
        (None, "xcmax.runtime-qualification-evidence.v1", "current", "BLOCKED"),
    ],
)
def test_protected_run_classifies_preflight_auth_evidence(
    protected_holdout_steps, tmp_path, http_status, schema, source_sha, expected
):
    marker = next(s for s in protected_holdout_steps if "holdout_13x3_status.json" in s.get("run", ""))
    script = marker["run"].split("<<'PYTHON'\n", 1)[1].rsplit("\nPYTHON", 1)[0]
    reports = tmp_path / "test_reports"
    reports.mkdir()
    (reports / "holdout_runtime_preflight.json").write_text(json.dumps({
        "source_sha": source_sha,
        "status": "BLOCKED",
        "reason": "independent_deployment_qualification_failed",
    }))
    attempt = tmp_path / "xcagi-holdout-runtime-123-1" / "attempt-test"
    attempt.mkdir(parents=True)
    if http_status is not None:
        (attempt / "evidence.json").write_text(json.dumps({
            "schema": schema, "ok": False, "models": [{"gateway_http_status": http_status}],
        }))
    env = {
        **os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_SHA": "current",
        "GITHUB_RUN_ID": "123", "GITHUB_RUN_ATTEMPT": "1",
        "QUALIFICATION": "failure", "VERIFICATION": "skipped",
    }
    subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, check=True)
    result = json.loads((reports / "holdout_13x3_status.json").read_text())
    assert result["status"] == expected
    assert result["passed_all_trials"] is None
