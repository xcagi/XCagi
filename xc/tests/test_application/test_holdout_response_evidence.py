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
    "statuses,changes,expected",
    [
        ((401,), {}, "AUTH_BLOCKED"),
        ((200, 401), {}, "AUTH_BLOCKED"),
        ((500, 401), {}, "AUTH_BLOCKED"),
        ((401, 500), {}, "BLOCKED"),
        ((401, 200), {}, "BLOCKED"),
        ((401, None), {}, "BLOCKED"),
        ((429,), {}, "BLOCKED"),
        (("401",), {}, "BLOCKED"),
        ((401.0,), {}, "BLOCKED"),
        ((401,), {"schema": "unrelated"}, "BLOCKED"),
        ((401,), {"source_sha": "stale"}, "BLOCKED"),
        ((401,), {"outcome": "skipped"}, "BLOCKED"),
        ((401,), {"ci_run_attempt": "2"}, "BLOCKED"),
        ((401,), {"failed_model_route": None}, "BLOCKED"),
        ((401,), {"route_identity": "different"}, "BLOCKED"),
        ((401,), {"host_identity": {"git_sha": "stale"}}, "BLOCKED"),
        ((401,), {"extra_attempt": True}, "BLOCKED"),
        ((401,), {"ok": True}, "BLOCKED"),
        ((), {}, "BLOCKED"),
    ],
)
def test_protected_run_classifies_preflight_auth_evidence(
    protected_holdout_steps, tmp_path, statuses, changes, expected
):
    marker = next(
        s for s in protected_holdout_steps if "holdout_13x3_status.json" in s.get("run", "")
    )
    script = marker["run"].split("<<'PYTHON'\n", 1)[1].rsplit("\nPYTHON", 1)[0]
    reports = tmp_path / "test_reports"
    reports.mkdir()
    setup = {
        "source_sha": "current",
        "status": "BLOCKED",
        "reason": "independent_deployment_qualification_failed",
        "ci_run_id": "123",
        "ci_run_attempt": "1",
        "failed_model_route": "route-1",
    }
    setup.update(
        {
            key: changes[key]
            for key in ("source_sha", "ci_run_attempt", "failed_model_route")
            if key in changes
        }
    )
    (reports / "holdout_runtime_preflight.json").write_text(json.dumps(setup))
    root = tmp_path / "xcagi-holdout-runtime-123-1"
    attempt = root / ("attempt-" + "a" * 32)
    attempt.mkdir(parents=True)
    if changes.get("extra_attempt"):
        (root / ("attempt-" + "b" * 32)).mkdir()
    if statuses:
        evidence = {
            "schema": "xcmax.runtime-qualification-evidence.v1",
            "ok": False,
            "route_identity": "route-1",
            "error_code": "runtime_model_probe_failed",
            "host_identity": {"git_sha": "current"},
            "models": [
                {"completed": True, "gateway_http_status": status}
                if status == 200
                else {
                    "completed": False,
                    "gateway_http_status": status,
                    "error_type": "HTTPStatusError",
                    "error_code": "runtime_model_probe_failed",
                }
                for status in statuses
            ],
        }
        evidence.update(
            {
                key: changes[key]
                for key in ("schema", "route_identity", "host_identity", "ok")
                if key in changes
            }
        )
        (attempt / "evidence.json").write_text(json.dumps(evidence))
    env = {
        **os.environ,
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_SHA": "current",
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "1",
        "QUALIFICATION": changes.get("outcome", "failure"),
        "VERIFICATION": "skipped",
    }
    subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, check=True)
    result = json.loads((reports / "holdout_13x3_status.json").read_text())
    assert result["status"] == expected
    assert result["passed_all_trials"] is None


@pytest.mark.parametrize(
    "statuses,expected", [([401, 500], "BLOCKED"), ([500, 401], "AUTH_BLOCKED")]
)
def test_classifier_uses_terminal_observation_from_runtime_qualifier(
    protected_holdout_steps, tmp_path, monkeypatch, statuses, expected
):
    import httpx

    from app.build_identity import verified_source_sha
    from app.infrastructure.xiaox import qualification

    observed = iter(statuses)

    class LocalGateway(qualification.IndependentModelTransport):
        def __init__(self, route):
            super().__init__(route)
            self._http = httpx.MockTransport(lambda request: httpx.Response(next(observed)))

    async def run_probe(settings, owner_hash, probe):
        app = qualification._probe_app(settings.route, probe, "test-token", "test-mcp")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url="http://test"
        ) as client:
            for _ in statuses:
                response = await client.post(
                    "/v1/responses",
                    headers={"Authorization": "Bearer test-token"},
                    json={"stream": True, "model": "fixture", "input": "probe", "tools": []},
                )
                assert response.status_code == 502

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(qualification, "verify_installation", lambda: None)
    monkeypatch.setattr(qualification, "IndependentModelTransport", LocalGateway)
    monkeypatch.setattr(qualification, "_run_probe", run_probe)
    for key, value in {
        "GITHUB_SHA": verified_source_sha(),
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "1",
        "RUNNER_TEMP": str(tmp_path),
        "OPENAI_BASE_URL": "http://127.0.0.1:43981/v1",
        "OPENAI_MODEL": "fixture",
        "OPENAI_API_KEY": "synthetic",
        "QUALIFICATION": "failure",
        "VERIFICATION": "skipped",
        "HOLDOUT_ROUTE_METADATA": json.dumps(
            {
                "provider_id": "fixture",
                "upstream_vendor": "fixture",
                "context_window": 32000,
                "max_output_tokens": 4000,
                "response_model": "fixture",
                "gateway_kind": "litellm",
            }
        ),
    }.items():
        monkeypatch.setenv(key, value)
    qualify = next(s for s in protected_holdout_steps if s.get("id") == "qualify")
    marker = next(
        s for s in protected_holdout_steps if "holdout_13x3_status.json" in s.get("run", "")
    )
    # The workflow sets this only within the preflight interpreter.
    with monkeypatch.context() as scoped:
        scoped.setenv("XCAGI_AGENT_RUNTIME_CONFIG", "")
        with pytest.raises(SystemExit) as failure:
            exec(qualify["run"].split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0], {})
        assert failure.value.code == 1
    script = marker["run"].split("<<'PYTHON'\n", 1)[1].rsplit("\nPYTHON", 1)[0]
    subprocess.run([sys.executable, "-c", script], check=True)
    reports = tmp_path / "test_reports"
    (original,) = (reports / "holdout_runtime_evidence").glob("attempt-*/evidence.json")
    assert [
        model["gateway_http_status"] for model in json.loads(original.read_text())["models"]
    ] == statuses
    result = json.loads((reports / "holdout_13x3_status.json").read_text())
    assert result["status"] == expected
    assert result["passed_all_trials"] is None


@pytest.mark.parametrize(
    "missing,passed,verification,expected",
    [
        ([{"task_id": "case13", "trial": 2}], 12, "skipped", "BLOCKED"),
        (None, 12, "skipped", "BLOCKED"),
        ([], 12, "skipped", "FAIL"),
        ([], 13, "success", "PASS"),
    ],
)
def test_protected_run_requires_complete_model_coverage_before_scoring(
    protected_holdout_steps, tmp_path, missing, passed, verification, expected
):
    marker = next(
        s for s in protected_holdout_steps if "holdout_13x3_status.json" in s.get("run", "")
    )
    script = marker["run"].split("<<'PYTHON'\n", 1)[1].rsplit("\nPYTHON", 1)[0]
    reports = tmp_path / "test_reports"
    reports.mkdir()
    report = {
        "source_sha": "current",
        "ci_run_id": "123",
        "ci_run_attempt": "1",
        "total_tasks": 13,
        "trials": 3,
        "model_responses": 39 if missing == [] else 38,
        "passed_all_trials": passed,
        "unverified_categories": {},
        "startup_blocked_tasks": [],
        "score_status": "VERIFIED",
        "gate_passed": verification == "success",
        "execution_mode": "model_workflow",
    }
    if missing is not None:
        report["missing_model_trials"] = missing
    (reports / "task_holdout_report.json").write_text(json.dumps(report))
    env = {
        **os.environ,
        "GITHUB_SHA": "current",
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "1",
        "QUALIFICATION": "success",
        "VERIFICATION": verification,
    }
    subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, check=True)
    result = json.loads((reports / "holdout_13x3_status.json").read_text())
    assert result["status"] == expected
    if expected == "BLOCKED":
        assert result["reason"] == "real_model_response_missing"
