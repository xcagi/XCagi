"""Execute the retained browser workflow's real JUnit acceptance steps."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "evidence_kind,report,adapter",
    [
        (kind, status, None)
        for kind in ("runtime", "agent")
        for status in ("passed", "missing", "empty", "skipped", "failure", "error")
    ]
    + [
        ("runtime", "missing-case", "agent"),
        ("runtime", "missing-case", "computer"),
        ("runtime", "skipped", "computer"),
        ("runtime", "failure", "computer"),
    ],
)
def test_browser_contract_rejects_missing_or_unexecuted_evidence(
    tmp_path, report, evidence_kind, adapter
):
    import xml.etree.ElementTree as ET

    source = ROOT / "xc/.github/workflows/browser-runtime.yml"
    workflow = yaml.load(source.read_text(), Loader=yaml.BaseLoader)
    for event in ("push", "pull_request"):
        paths = workflow["on"][event]["paths"]
        assert "app/infrastructure/browser/**" in paths
        assert "app/domain/browser_*.py" in paths
        assert "tests/test_application/test_browser_agent_e2e.py" in paths
        assert "ops/deploy/requirements-server-api.lock.txt" in paths
    job = workflow["jobs"]["browser-runtime-e2e"]
    assert job["env"]["XCMAX_BROWSER_REQUIRE_REAL"] == "1"
    assert not job.get("continue-on-error")
    steps = job["steps"]
    step = next(
        s
        for s in steps
        if s.get("name", "").startswith("Reject missing")
        and ("Agent browser" in s["name"]) == (evidence_kind == "agent")
    )
    assert step["if"] == "always()"
    runtime = next(s for s in steps if s.get("name", "").startswith("Run the real browser"))
    server = next(s for s in steps if s.get("id") == "server_dependencies")
    agent = next(s for s in steps if s.get("name", "").startswith("Run the real approved"))
    assert steps.index(runtime) < steps.index(server) < steps.index(agent)
    assert "tests/test_application/test_browser_agent_e2e.py" in agent["run"]
    report_name = "agent-results.xml" if evidence_kind == "agent" else "results.xml"
    required_names = (
        ("test_approved_agent_spawns_real_browser_and_reuses_durable_receipt",)
        if evidence_kind == "agent"
        else (
            "test_form_receipt_upload_and_durable_download",
            "test_context_isolation_between_runs",
            "test_screenshot_masks_embedded_frame_rectangle[agent]",
            "test_screenshot_masks_embedded_frame_rectangle[computer]",
            "test_browser_executes_under_default_tool_worker_resource_limits",
        )
    )
    if report != "missing":
        evidence = tmp_path / "browser-runtime"
        evidence.mkdir()
        suite = ET.Element("testsuite")
        if report != "empty":
            for case_name in required_names:
                status = (
                    report if adapter is None or case_name.endswith(f"[{adapter}]") else "passed"
                )
                if status == "missing-case":
                    continue
                case = ET.SubElement(suite, "testcase", name=case_name)
                if status != "passed":
                    ET.SubElement(case, status)
        ET.ElementTree(suite).write(evidence / report_name, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-c", step["run"]],
        env={**os.environ, "RUNNER_TEMP": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == (0 if report == "passed" else 1), result.stderr
