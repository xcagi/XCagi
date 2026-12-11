"""Daily scanner reports must not be forged or lost behind protected main."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/fhd-security-metrics-collect.yml"


def test_daily_reports_are_persistent_and_scanner_gate_is_not_weakened():
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    collect = data["jobs"]["collect"]
    steps = collect["steps"]
    assert collect["if"] == "github.ref == 'refs/heads/main'"
    assert collect["environment"] == "security-evidence-main"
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
    # A warm public Maven dependency cache may avoid upstream 429s; it must
    # never replace complete dependency resolution with an offline partial scan.
    java = next(s for s in steps if s.get("id") == "java")
    assert java["with"]["cache"] == "maven"
    assert java["with"]["cache-dependency-path"].endswith("/java_payment_service/pom.xml")
    warm = next(s for s in steps if s.get("name", "").startswith("Populate uncached Maven"))
    assert 'org.apache.maven.plugins:maven-dependency-plugin:3.11.0:resolve >"$SCAN_DIR/private/maven-resolution.log" 2>&1' in warm["run"]
    assert steps.index(java) < steps.index(warm) < steps.index(trivy)
    assert "--offline-scan" not in trivy["run"] and "--skip-java-db-update" not in trivy["run"]

    upload = next(s for s in steps if "upload-artifact" in s.get("uses", ""))
    assert upload["if"].startswith("always()")
    assert upload["with"]["if-no-files-found"] == "error"
    assert upload["with"]["retention-days"] == 90
    assert "${{ github.run_id }}" in upload["with"]["name"]
    assert upload["with"]["path"].splitlines() == [
        "${{ env.SCAN_DIR }}/public/" + scanner + "-${{ env.SCAN_DATE }}.json"
        for scanner in ("gitleaks", "trivy")
    ]
    archive = next(s for s in steps if s.get("id") == "archive")
    assert archive["if"] == "always() && steps.install.outcome == 'success'"
    assert "private_scan_archive.py" in archive["run"]
    assert '--reports-dir "$SCAN_DIR/private"' in archive["run"]
    assert steps.index(archive) < steps.index(upload)
    assert not archive.get("continue-on-error")
    secret_names = {
        "XCAGI_EVIDENCE_SSH_KEY",
        "XCAGI_EVIDENCE_KNOWN_HOSTS",
        "XCAGI_EVIDENCE_REST_PASSWORD",
        "XCAGI_EVIDENCE_REPOSITORY_PASSWORD",
    }
    assert set(archive["env"]) == secret_names
    assert all(not secret_names.intersection(s.get("env", {})) for s in steps if s is not archive)
    guard = next(s for s in steps if s.get("name", "").startswith("Enforce scanner outcomes"))
    assert guard["if"] == (
        "always() && (steps.gitleaks.outcome != 'success' || steps.trivy.outcome != 'success' || steps.archive.outcome != 'success')"
    )
    assert guard["run"] == "exit 1"
    assert all("git push" not in s.get("run", "") for s in steps)


def test_retired_daily_scan_is_not_a_second_workflow_source():
    assert not (ROOT / "xc/.github/workflows/security-metrics-collect.yml").exists()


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
