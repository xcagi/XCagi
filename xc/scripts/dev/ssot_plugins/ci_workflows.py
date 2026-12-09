"""Validate the active workflows in the standalone XCagi repository."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

WORKFLOWS = Path(__file__).resolve().parents[4] / ".github" / "workflows"


def check_drift() -> int:
    for name in (
        "engineering-checks.yml",
        "gitleaks.yml",
        "task-holdout-real-model.yml",
        "fhd-ai-self-heal.yml",
        "fhd-closure-evidence-report.yml",
        "fhd-ai-issue-implement.yml",
        "fhd-para-github-worker.yml",
        "fhd-agent-cross-module-contracts.yml",
        "fhd-changelog-gate.yml",
        "fhd-mod-auto-publish.yml",
        "fhd-ci-mobile-flutter.yml",
        "fhd-windows-backend-runtime.yml",
        "fhd-release-convergence-readback.yml",
        "fhd-upgrade-rollback-evidence.yml",
    ):
        if not (WORKFLOWS / name).is_file():
            print(f"ci-workflows: missing {name}", file=sys.stderr)
            return 1
    for path in sorted(WORKFLOWS.iterdir()):
        if path.suffix not in {".yml", ".yaml"}:
            continue
        try:
            # Preserve GitHub's literal key "on" under YAML 1.1.
            workflow = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
        except (OSError, yaml.YAMLError) as exc:
            print(f"ci-workflows: {path.name}: {exc}", file=sys.stderr)
            return 1
        if not (
            isinstance(workflow, dict)
            and workflow.get("on")
            and isinstance(workflow.get("jobs"), dict)
            and workflow["jobs"]
        ):
            print(f"ci-workflows: missing trigger or jobs in {path.name}", file=sys.stderr)
            return 1
    result = subprocess.run(
        [
            sys.executable,
            str(Path(__file__).resolve().parents[1] / "publish_ci_workflows_to_root.py"),
            "--check",
        ],
        check=False,
    )
    if result.returncode:
        return result.returncode
    print("ci-workflows: OK")
    return 0


def run(action: str, domain: dict[str, Any], *, dry_run: bool = True) -> int:
    return check_drift() if action == "check" else 2


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1] if len(sys.argv) > 1 else "check", {}))
