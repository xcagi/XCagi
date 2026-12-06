"""Publish only aggregate counts from native scanner reports on a public runner."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM")
FINDINGS_EXIT = 10


def scan_counts(scanner: str, payload: dict, status: int) -> dict[str, int]:
    if status not in (0, FINDINGS_EXIT):
        raise ValueError("scanner failed")
    if scanner == "gitleaks":
        runs = payload.get("runs")
        if not isinstance(runs, list) or not runs:
            raise ValueError("incomplete SARIF")
        count = 0
        for run in runs:
            results = run.get("results") if isinstance(run, dict) else None
            if not isinstance(results, list) or not all(
                isinstance(r, dict) and r.get("ruleId") for r in results
            ):
                raise ValueError("invalid SARIF results")
            count += len(results)
        counts = {"findings": count}
    elif scanner == "trivy":
        results = payload.get("Results")
        if payload.get("SchemaVersion") != 2 or not isinstance(results, list) or not results:
            raise ValueError("incomplete Trivy report")
        counts = dict.fromkeys(SEVERITIES, 0)
        for result in results:
            if not isinstance(result, dict) or not result.get("Target"):
                raise ValueError("invalid Trivy target")
            for category in ("Vulnerabilities", "Secrets", "Misconfigurations"):
                findings = result.get(category, [])
                if not isinstance(findings, list):
                    raise ValueError("invalid Trivy findings")
                for finding in findings:
                    if not isinstance(finding, dict) or finding.get("Severity") not in counts:
                        raise ValueError("invalid Trivy severity")
                    counts[finding["Severity"]] += 1
    else:
        raise ValueError("unsupported scanner")
    if bool(sum(counts.values())) != (status == FINDINGS_EXIT):
        raise ValueError("scanner exit and report disagree")
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scanner", choices=("gitleaks", "trivy"))
    parser.add_argument("status", type=int)
    args = parser.parse_args()
    base = Path(os.environ["SCAN_DIR"])
    try:
        raw = json.loads((base / "private" / f"{args.scanner}.json").read_bytes())
        if not isinstance(raw, dict):
            raise ValueError("invalid report")
        counts = scan_counts(args.scanner, raw, args.status)
    except (OSError, ValueError, TypeError):
        print(f"{args.scanner} did not produce a consistent complete scan")
        return 1
    receipt = {"scanner": args.scanner, "counts": counts, "source_sha": os.environ["GITHUB_SHA"]}
    public = base / "public" / f"{args.scanner}-{os.environ['SCAN_DATE']}.json"
    public.write_text(json.dumps(receipt, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(counts, sort_keys=True))
    return int(args.scanner == "trivy" and args.status == FINDINGS_EXIT)


if __name__ == "__main__":
    raise SystemExit(main())
