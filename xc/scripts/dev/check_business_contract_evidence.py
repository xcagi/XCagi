#!/usr/bin/env python3
"""业务契约目录与执行证据校验。ci-gate 只认本次 JUnit，不认手写 PASS。"""

from __future__ import annotations

import argparse
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

FHD_ROOT = Path(__file__).resolve().parents[2]
CATALOG = FHD_ROOT / "config" / "business_contracts.json"
STATUSES = {"PASS", "FAIL", "BLOCKED", "NOT RUN", "NOT APPLICABLE"}


def _floor_requirements(
    path: Path | None = None,
) -> tuple[tuple[str, ...], dict[str, str], dict[str, list[str]]]:
    target = path or (FHD_ROOT / "config" / "business_contract_floor.json")
    data = json.loads(target.read_text(encoding="utf-8"))
    required = tuple(str(item) for item in data["required_scenarios"])
    tests = {str(key): str(value) for key, value in data["required_tests"].items()}
    return required, tests, data.get("required_parameters", {})


MINIMUM_REQUIRED, REQUIRED_TESTS, REQUIRED_PARAMETERS = _floor_requirements()
PARAMETERS_BY_NODE = {REQUIRED_TESTS[key]: ids for key, ids in REQUIRED_PARAMETERS.items()}


def load_catalog(path: Path | None = None) -> dict:
    target = path or CATALOG
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("contracts"), list):
        raise ValueError("catalog is not an object with contracts")
    return data


def catalog_errors(data: dict) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    required: set[str] = set()
    for item in data.get("contracts") or []:
        if not isinstance(item, dict):
            errors.append("contract entry is not an object")
            continue
        scenario_id = str(item.get("scenario_id") or "")
        if not scenario_id or scenario_id in seen:
            errors.append(f"missing or duplicate scenario_id: {scenario_id}")
        seen.add(scenario_id)
        for field in (
            "requirement_id",
            "rule",
            "source",
            "preconditions",
            "inputs",
            "allowed",
            "forbidden_effects",
            "oracle",
            "tests",
            "boundary",
            "fault_version",
            "platforms",
            "database_modes",
            "required_for_merge",
        ):
            if field not in item:
                errors.append(f"{scenario_id}: missing {field}")
        boundary = item.get("boundary") if isinstance(item.get("boundary"), dict) else {}
        execution = boundary.get("execution")
        if item.get("required_for_merge") is True:
            required.add(scenario_id)
            if execution != "real":
                errors.append(f"{scenario_id}: required scenario is not a real execution")
            tests = item.get("tests")
            if not isinstance(tests, list) or not tests:
                errors.append(f"{scenario_id}: required scenario has no test")
            elif any(not isinstance(node, str) or not node.strip() for node in tests):
                errors.append(f"{scenario_id}: invalid required test")
            expected = REQUIRED_TESTS.get(scenario_id)
            if expected and (not isinstance(tests, list) or expected not in tests):
                errors.append(f"required test removed: {scenario_id} {expected}")
        elif execution == "PASS":
            errors.append(f"{scenario_id}: catalog cannot declare PASS")
    missing = [item for item in MINIMUM_REQUIRED if item not in required]
    if missing:
        errors.append("required scenarios removed: " + ", ".join(missing))
    return errors


def requirement_rollup(data: dict) -> dict[str, str]:
    """A requirement passes only when every scenario under it has real evidence.

    One passing child leaves the requirement NOT RUN.
    """
    grouped: dict[str, list[dict]] = {}
    for item in data.get("contracts") or []:
        if isinstance(item, dict):
            grouped.setdefault(str(item.get("requirement_id") or ""), []).append(item)
    result: dict[str, str] = {}
    for requirement_id, items in grouped.items():
        complete = True
        for item in items:
            boundary = item.get("boundary") if isinstance(item.get("boundary"), dict) else {}
            if (
                boundary.get("execution") != "real"
                or not item.get("tests")
                or item.get("known_defects")
            ):
                complete = False
        result[requirement_id] = "PASS" if complete else "NOT RUN"
    return result


def floor_errors(floor: dict) -> list[str]:
    """Fail when this change drops a scenario or test that the floor still requires.

    CI loads the floor from ``origin/main`` once that file exists there. Editing
    the copy in the pull request does not replace that floor.
    """
    errors: list[str] = []
    required = floor.get("required_scenarios")
    tests = floor.get("required_tests")
    if not isinstance(required, list) or not isinstance(tests, dict):
        return ["floor file is missing required_scenarios or required_tests"]
    for scenario_id in required:
        if scenario_id not in MINIMUM_REQUIRED:
            errors.append(f"main still requires {scenario_id}")
    for scenario_id, node_id in tests.items():
        if REQUIRED_TESTS.get(str(scenario_id)) != node_id:
            errors.append(f"main still requires {scenario_id} {node_id}")
    for scenario_id, ids in floor.get("required_parameters", {}).items():
        for missing in sorted(set(ids).difference(REQUIRED_PARAMETERS.get(scenario_id, []))):
            errors.append(f"main still requires {scenario_id} parameter {missing}")
    return errors


def _case_status(case: ET.Element) -> tuple[str, str]:
    for child in case:
        if child.tag == "failure":
            return "FAIL", (child.get("message") or child.text or "failed").strip()
        if child.tag == "error":
            return "FAIL", (child.get("message") or child.text or "error").strip()
        if child.tag == "skipped":
            return "NOT RUN", (child.get("message") or "skipped").strip()
    return "PASS", ""


def case_nodeid(classname: str, name: str) -> str:
    """Rebuild a pytest nodeid, including the class and parameters."""
    parts = classname.split(".")
    classes: list[str] = []
    while parts and parts[-1][:1].isupper():
        classes.append(parts.pop())
    classes.reverse()
    module = "/".join(parts)
    if not module.endswith(".py"):
        module += ".py"
    body = "::".join(classes + [name]) if classes else name
    return f"{module}::{body}"


def required_node_ids(
    data: dict | None = None, *, floor: dict | None = None
) -> dict[str, list[str]]:
    """Required scenarios keep their gate test and every test the catalog lists."""
    catalog = data if data is not None else load_catalog()
    required = REQUIRED_TESTS if floor is None else floor["required_tests"]
    nodes = {key: [value] for key, value in required.items()}
    for item in catalog.get("contracts") or []:
        if not isinstance(item, dict):
            continue
        scenario_id = str(item.get("scenario_id") or "")
        if not scenario_id or (
            scenario_id not in nodes and item.get("required_for_merge") is not True
        ):
            continue
        scenario_nodes = nodes.setdefault(scenario_id, [])
        for node_id in item.get("tests") or []:
            if isinstance(node_id, str) and node_id not in scenario_nodes:
                scenario_nodes.append(node_id)
    return nodes


def attempts_for_nodes(paths: list[Path], node_ids: list[str]) -> list[dict]:
    found: list[dict] = []
    for node_id in node_ids:
        rows = junit_attempts(paths, node_id)
        if rows:
            found.extend(rows)
            continue
        found.append(
            {
                "n": len(found) + 1,
                "status": "NOT RUN",
                "failure": f"missing {node_id}",
                "evidence_path": "",
            }
        )
    for index, item in enumerate(found, start=1):
        item["n"] = index
    return found


def junit_attempts(paths: list[Path], node_id: str) -> list[dict]:
    """Collect attempts for a nodeid.

    A parameterized selector must account for each ID in the protected floor.
    Keep all actual attempts, including re-runs, so earlier failures remain visible.
    """
    attempts: list[dict] = []
    param_prefix = node_id + "["
    expected = {f"{node_id}[{param}]" for param in PARAMETERS_BY_NODE.get(node_id, ())}
    observed: set[str] = set()
    for path in paths:
        root = ET.fromstring(path.read_bytes())
        for case in root.iter("testcase"):
            case_name = case.get("name") or ""
            classname = case.get("classname") or ""
            candidate = case_nodeid(classname, case_name)
            if candidate != node_id and not candidate.startswith(param_prefix):
                continue
            status, detail = _case_status(case)
            if expected and candidate == node_id and status == "PASS":
                continue
            if candidate != node_id:
                observed.add(candidate)
            attempts.append(
                {
                    "n": len(attempts) + 1,
                    "status": status,
                    "failure": detail,
                    "evidence_path": str(path),
                }
            )
    for missing in sorted(expected - observed):
        attempts.append(
            {
                "n": len(attempts) + 1,
                "status": "NOT RUN",
                "failure": f"missing {missing}",
                "evidence_path": "",
            }
        )
    return attempts


def scenario_from_attempts(scenario_id: str, attempts: list[dict]) -> dict:
    if not attempts:
        status = "NOT RUN"
    elif any(item["status"] != "PASS" for item in attempts):
        status = "FAIL" if any(item["status"] == "FAIL" for item in attempts) else "NOT RUN"
    else:
        status = "PASS"
    return {"scenario_id": scenario_id, "status": status, "attempts": attempts}


def validate(
    evidence: dict, *, expected_sha: str, required_ids: tuple[str, ...], allow_not_applicable: bool
) -> list[str]:
    errors: list[str] = []
    if not isinstance(evidence, dict):
        return ["evidence is not an object"]
    if evidence.get("source_sha") != expected_sha or not expected_sha:
        errors.append("source sha does not match the candidate")
    for field in ("run_id", "run_attempt", "execution_environment", "data_version"):
        if not str(evidence.get(field) or "").strip():
            errors.append(f"{field} is not bound")
    scenarios = evidence.get("scenarios")
    if not isinstance(scenarios, list):
        return errors + ["scenarios missing"]
    by_id = {}
    for item in scenarios:
        if not isinstance(item, dict) or not item.get("scenario_id"):
            errors.append("scenario entry is damaged")
            continue
        if item["scenario_id"] in by_id:
            errors.append(f"{item['scenario_id']}: duplicate scenario result")
            continue
        by_id[item["scenario_id"]] = item
    for scenario_id in required_ids:
        item = by_id.get(scenario_id)
        if item is None:
            errors.append(f"{scenario_id}: no result")
            continue
        status = item.get("status")
        attempts = item.get("attempts")
        if status not in STATUSES or not isinstance(attempts, list):
            errors.append(f"{scenario_id}: damaged result")
            continue
        if (
            status == "FAIL"
            or status in {"NOT RUN", "BLOCKED"}
            or (status == "NOT APPLICABLE" and not allow_not_applicable)
        ):
            errors.append(f"{scenario_id}: {status} is not PASS")
        if status == "NOT APPLICABLE" and not str(item.get("reason") or "").strip():
            errors.append(f"{scenario_id}: NOT APPLICABLE without a reason")
        if status == "PASS":
            if not attempts or any(entry.get("status") != "PASS" for entry in attempts):
                errors.append(f"{scenario_id}: PASS hides an earlier or missing failure")
            if attempts and attempts[0].get("status") != "PASS":
                errors.append(f"{scenario_id}: first result was not kept")
    return errors


def evidence_from_junit(
    paths: list[Path],
    *,
    source_sha: str,
    run_id: str,
    run_attempt: str,
    required_nodes: dict[str, list[str]] | None = None,
) -> dict:
    nodes = required_node_ids() if required_nodes is None else required_nodes
    return {
        "source_sha": source_sha,
        "test_sha": source_sha,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "execution_environment": "github-actions",
        "data_version": "repository-fixtures",
        "platform": "github-actions",
        "database_mode": "sqlite",
        "configuration": {"process": "spawn", "database": "temporary sqlite"},
        "real": ["sqlite", "approval resume", "inventory", "shipment rows", "xlsx"],
        "doubles": ["fixed approval plan"],
        "scenarios": [
            scenario_from_attempts(scenario_id, attempts_for_nodes(paths, node_ids))
            for scenario_id, node_ids in nodes.items()
        ],
    }


def not_applicable_evidence(
    *,
    source_sha: str,
    run_id: str,
    run_attempt: str,
    reason: str,
    required_ids: tuple[str, ...] | None = None,
) -> dict:
    if required_ids is None:
        required_ids = tuple(required_node_ids())
    return {
        "source_sha": source_sha,
        "test_sha": source_sha,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "execution_environment": "github-actions",
        "data_version": "repository-fixtures",
        "platform": "github-actions",
        "database_mode": "not-started",
        "configuration": {},
        "real": [],
        "doubles": [],
        "scenarios": [
            {
                "scenario_id": scenario_id,
                "status": "NOT APPLICABLE",
                "reason": reason,
                "attempts": [],
            }
            for scenario_id in required_ids
        ],
    }


def _sha40(value: str) -> bool:
    return len(value) == 40 and all(char in "0123456789abcdef" for char in value)


def ci_gate(
    shards: Path,
    *,
    source_sha: str,
    run_id: str,
    run_attempt: str,
    backend: str,
    evidence_out: Path | None = None,
) -> dict:
    if not _sha40(source_sha):
        raise ValueError("source sha must be 40 lowercase hex characters")
    catalog = load_catalog()
    if problems := catalog_errors(catalog):
        raise ValueError("; ".join(problems))
    required_nodes = required_node_ids(catalog)
    required_ids = tuple(required_nodes)
    if backend == "skipped":
        evidence = not_applicable_evidence(
            source_sha=source_sha,
            run_id=run_id,
            run_attempt=run_attempt,
            reason="change classifier found no backend-relevant paths; the scenario was not started",
            required_ids=required_ids,
        )
    else:
        reports = sorted(shards.glob("**/full.xml"))
        if not reports:
            raise ValueError("backend ran but no junit evidence was produced")
        evidence = evidence_from_junit(
            reports,
            source_sha=source_sha,
            run_id=run_id,
            run_attempt=run_attempt,
            required_nodes=required_nodes,
        )
    errors = validate(
        evidence,
        expected_sha=source_sha,
        required_ids=required_ids,
        allow_not_applicable=backend == "skipped",
    )
    if evidence_out is not None:
        evidence_out.write_text(json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    if errors:
        raise ValueError("; ".join(errors))
    return evidence


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog")
    sub.add_parser(
        "test-nodes", help="print the distinct required pytest nodes for the current catalog"
    )
    floor = sub.add_parser("floor")
    floor.add_argument("--floor", type=Path, required=True)
    gate = sub.add_parser("ci-gate")
    gate.add_argument("--source-sha", required=True)
    gate.add_argument("--run-id", required=True)
    gate.add_argument("--run-attempt", required=True)
    gate.add_argument("--shards", type=Path, default=Path("shards"))
    gate.add_argument("--backend", choices=["ran", "skipped"], required=True)
    gate.add_argument("--evidence-out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command in {"catalog", "test-nodes"}:
            data = load_catalog()
            errors = catalog_errors(data)
            if errors:
                print("\n".join(errors), file=sys.stderr)
                return 1
            required_nodes = required_node_ids(data)
            if args.command == "test-nodes":
                nodes = {node for group in required_nodes.values() for node in group}
                print("\n".join(sorted(nodes)))
                return 0
            print(f"business contracts ok: required={','.join(required_nodes)}")
            return 0
        if args.command == "floor":
            errors = floor_errors(json.loads(args.floor.read_text(encoding="utf-8")))
            if errors:
                print("\n".join(errors), file=sys.stderr)
                return 1
            print(f"business contract floor held: required={','.join(MINIMUM_REQUIRED)}")
            return 0
        evidence = ci_gate(
            args.shards,
            source_sha=args.source_sha,
            run_id=args.run_id,
            run_attempt=args.run_attempt,
            backend=args.backend,
            evidence_out=args.evidence_out,
        )
    except (OSError, ValueError, ET.ParseError, json.JSONDecodeError) as exc:
        print(f"business contract evidence rejected: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(evidence, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
