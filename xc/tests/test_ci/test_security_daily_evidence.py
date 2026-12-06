"""Daily scanner reports must not be forged or lost behind protected main."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOWS = (
    "xc/.github/workflows/security-metrics-collect.yml",
    ".github/workflows/fhd-security-metrics-collect.yml",
)


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_daily_reports_are_persistent_and_scanner_gate_is_not_weakened(workflow):
    data = yaml.safe_load((ROOT / workflow).read_text(encoding="utf-8"))
    assert data["permissions"]["contents"] == "read"
    steps = data["jobs"]["collect"]["steps"]
    if workflow == WORKFLOWS[1]:
        # A public Actions artifact expires within 90 days. The restricted
        # 120-day scanner original has a separate acceptance owner (#407).
        triggers = data.get("on", data.get(True))
        assert triggers["schedule"] == [{"cron": "30 0 * * *"}]
        assert "workflow_dispatch" in triggers
        assert data["permissions"] == {"contents": "read"}
        assert next(s for s in steps if "checkout" in s.get("uses", ""))["with"] == {
            "fetch-depth": 0,
            "persist-credentials": False,
        }
        for scanner in ("gitleaks", "trivy"):
            scan = next(s for s in steps if s.get("id") == scanner)
            assert scan["continue-on-error"] is True
            assert f'daily_scan_counts.py {scanner} "$status"' in scan["run"]
            assert "--exit-code 10" in scan["run"]
            assert f'>"$SCAN_DIR/private/{scanner}.log" 2>&1' in scan["run"]
        gitleaks = next(s for s in steps if s.get("id") == "gitleaks")
        assert "--redact" in gitleaks["run"]
        assert "--log-opts=HEAD" in gitleaks["run"]
        trivy = next(s for s in steps if s.get("id") == "trivy")
        assert "--severity CRITICAL,HIGH,MEDIUM" in trivy["run"]
        upload = next(s for s in steps if "upload-artifact" in s.get("uses", ""))
        assert upload["if"].startswith("always()")
        assert upload["with"]["if-no-files-found"] == "error"
        assert upload["with"]["retention-days"] == 90
        assert "${{ github.run_id }}" in upload["with"]["name"]
        assert upload["with"]["path"].splitlines() == [
            "${{ env.SCAN_DIR }}/public/" + scanner + "-${{ env.SCAN_DATE }}.json"
            for scanner in ("gitleaks", "trivy")
        ]
        guard = next(s for s in steps if s.get("name", "").startswith("Enforce scanner outcomes"))
        assert guard["if"] == (
            "always() && (steps.gitleaks.outcome != 'success' || steps.trivy.outcome != 'success')"
        )
        assert guard["run"] == "exit 1"
        assert all("git push" not in s.get("run", "") for s in steps)
        return
    export = next(s for s in steps if s.get("name") == "Export gitleaks SARIF to metrics")
    assert 'test -s "metrics/gitleaks-${SCAN_DATE}.json"' in export["run"]
    assert "Missing or invalid gitleaks SARIF" in export["run"]
    assert "Gitleaks failed but reported no findings" in export["run"]
    assert '"runs":[{"results":[]}]' not in export["run"]
    upload = next(s for s in steps if s.get("uses") == "actions/upload-artifact@v4")
    assert upload["if"] == "always()"
    assert upload["with"]["retention-days"] == 120
    assert "${{ steps.metrics-date.outputs.date }}" in upload["with"]["path"]
    assert "${{ github.run_id }}" in upload["with"]["name"]
    assert "xc/metrics/gitleaks-" in upload["with"]["path"]
    assert "xc/metrics/trivy-" in upload["with"]["path"]
    assert all("git push" not in s.get("run", "") for s in steps)
    trivy = next(s for s in steps if s.get("id") == "trivy")
    assert trivy["with"]["exit-code"] == "1"
    guard = next(s for s in steps if s.get("name", "").startswith("Fail after preserving evidence"))
    assert guard["if"] == "always() && steps.trivy.outcome != 'success'"
    summary = next(s for s in steps if s.get("name") == "Verify and summarize scanner evidence")
    assert all(x in summary["run"] for x in ("CRITICAL", "HIGH", "MEDIUM"))


@pytest.mark.parametrize(
    "exit_code,report,passes",
    [
        (0, {"runs": [{"results": []}]}, True),
        (1, {"runs": [{"results": [{"ruleId": "synthetic"}]}]}, True),
        (1, {"runs": [{"results": []}]}, False),
        (125, None, False),
        (0, {"runs": "bad"}, False),
    ],
)
def test_export_rejects_missing_and_forged_empty_scans(
    tmp_path: Path, exit_code: int, report: dict | None, passes: bool
):
    data = yaml.safe_load((ROOT / WORKFLOWS[0]).read_text(encoding="utf-8"))
    script = next(
        s["run"]
        for s in data["jobs"]["collect"]["steps"]
        if s.get("name") == "Export gitleaks SARIF to metrics"
    )
    docker = tmp_path / "docker"
    stub = "#!/bin/sh\n"
    if report is not None:
        payload = json.dumps(report, separators=(",", ":"))
        stub += "mkdir -p metrics\n"
        stub += "printf '%s\\n' '" + payload + '\' > "metrics/gitleaks-$(date -u +%Y-%m-%d).json"\n'
    stub += f"exit {exit_code}\n"
    docker.write_text(stub, encoding="utf-8")
    docker.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert (result.returncode == 0) == passes, result.stderr.decode()


@pytest.mark.parametrize(
    "scanner,status,payload,expected_rc,expected_counts",
    [
        ("gitleaks", 0, {"runs": [{"results": []}]}, 0, {"findings": 0}),
        (
            "gitleaks",
            10,
            {"runs": [{"results": [{"ruleId": "private-marker"}]}]},
            0,
            {"findings": 1},
        ),
        ("gitleaks", 10, {"runs": [{"results": []}]}, 1, None),
        ("gitleaks", 0, {"runs": []}, 1, None),
        ("gitleaks", 1, {"runs": [{"results": []}]}, 1, None),
        ("gitleaks", 0, {"runs": [{"results": [{"ruleId": "private-marker"}]}]}, 1, None),
        (
            "trivy",
            0,
            {"SchemaVersion": 2, "Results": [{"Target": "private-marker"}]},
            0,
            {"CRITICAL": 0, "HIGH": 0, "MEDIUM": 0},
        ),
        (
            "trivy",
            10,
            {
                "SchemaVersion": 2,
                "Results": [
                    {
                        "Target": "private-marker",
                        "Secrets": [{"Severity": "HIGH", "Match": "private-marker"}],
                        "Vulnerabilities": [
                            {"Severity": "CRITICAL", "Description": "private-marker"}
                        ],
                    }
                ],
            },
            1,
            {"CRITICAL": 1, "HIGH": 1, "MEDIUM": 0},
        ),
        ("trivy", 10, {"SchemaVersion": 2, "Results": [{"Target": "private-marker"}]}, 1, None),
        ("trivy", 1, {"SchemaVersion": 2, "Results": [{"Target": "private-marker"}]}, 1, None),
        ("trivy", 0, {"SchemaVersion": 2, "Results": []}, 1, None),
        ("trivy", 0, {"Error": "private-marker"}, 1, None),
    ],
)
def test_public_counts_are_aggregate_only_and_preserve_scanner_outcomes(
    tmp_path: Path, scanner, status, payload, expected_rc, expected_counts
):
    import sys

    raw = tmp_path / "private"
    public = tmp_path / "public"
    raw.mkdir()
    public.mkdir()
    (raw / f"{scanner}.json").write_text(json.dumps(payload), encoding="utf-8")
    source_sha = "abcde" * 8
    env = {
        **os.environ,
        "SCAN_DIR": str(tmp_path),
        "SCAN_DATE": "2026-01-02",
        "GITHUB_SHA": source_sha,
    }
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "xc/scripts/security/daily_scan_counts.py"),
            scanner,
            str(status),
        ],
        env=env,
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == expected_rc
    assert b"private-marker" not in result.stdout + result.stderr
    if expected_counts is None:
        assert not list(public.iterdir())
    else:
        receipt = json.loads((public / f"{scanner}-2026-01-02.json").read_bytes())
        assert receipt == {"counts": expected_counts, "scanner": scanner, "source_sha": source_sha}
