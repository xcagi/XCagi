"""契约证据校验的正反例，以及 E23 回读能抓住重复插入。"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from scripts.dev import check_business_contract_evidence as business_gate
from scripts.dev.check_business_contract_evidence import (
    MINIMUM_REQUIRED,
    REQUIRED_TESTS,
    catalog_errors,
    ci_gate,
    evidence_from_junit,
    floor_errors,
    load_catalog,
    required_node_ids,
    requirement_rollup,
    validate,
)
from tests.test_application.test_idempotency_recovery_e23_e24 import (
    test_e23_kill_after_commit_returns_the_same_row,
)

CLASSNAME = "tests.test_application.test_idempotency_recovery_e23_e24"
NAME = "test_e23_kill_after_commit_returns_the_same_row"
EXPORT_CLASS = "tests.test_application.test_shipment_records_agent_routes"
EXPORT_NAME = "test_approved_shipment_then_export_uses_full_persisted_plan"
SALES_CLASS = "tests.test_application.test_sales_closed_loop_restart"
REVISION_CASES = ("absent", "empty", "wrong-digest", "non-ascii", "wrong-type")
SALES_CASES = [
    "test_sale_process_loss_and_backup_restore_preserve_one_original_effect[stock_written]",
    "test_sale_process_loss_and_backup_restore_preserve_one_original_effect[committed]",
    "test_persisted_sales_plan_survives_restart_and_exports_once[False-None]",
    "test_persisted_sales_plan_survives_restart_and_exports_once[True-None]",
    "test_persisted_sales_plan_survives_restart_and_exports_once[False-delete]",
    "test_persisted_sales_plan_survives_restart_and_exports_once[False-withdraw]",
]


def _case(classname: str, name: str, inner: str = "") -> str:
    return f"<testcase classname='{classname}' name='{name}'>{inner}</testcase>"


def _passing_pair() -> str:
    body = ""
    seen: set[str] = set()
    for node_ids in required_node_ids().values():
        for node_id in node_ids:
            if node_id in seen:
                continue
            seen.add(node_id)
            bits = node_id.split("::")
            classname = bits[0][:-3].replace("/", ".")
            if len(bits) > 2:
                classname += "." + ".".join(bits[1:-1])
            if node_id == REQUIRED_TESTS["R03-confirm-binding"]:
                body += "".join(_case(classname, f"{bits[-1]}[{case}]") for case in REVISION_CASES)
            else:
                body += _case(classname, bits[-1])
    return body


def _xml(body: str) -> str:
    return f"<testsuite tests='1'>{body}</testsuite>"


def _write(directory: Path, body: str, name: str = "full.xml") -> Path:
    shard = directory / "backend-shard-1-1"
    shard.mkdir(parents=True)
    path = shard / name
    path.write_text(_xml(body), encoding="utf-8")
    return path


def _evidence(paths: list[Path]) -> dict:
    return evidence_from_junit(paths, source_sha="abc", run_id="9", run_attempt="1")


def _validate(evidence: dict, expected_sha: str = "abc") -> list[str]:
    return validate(
        evidence,
        expected_sha=expected_sha,
        required_ids=MINIMUM_REQUIRED,
        allow_not_applicable=False,
    )


def test_catalog_keeps_the_required_readback_scenario():
    assert catalog_errors(load_catalog()) == []


def test_removing_the_required_scenario_is_rejected():
    data = load_catalog()
    data["contracts"] = [
        item for item in data["contracts"] if item["scenario_id"] not in MINIMUM_REQUIRED
    ]
    assert any("required scenarios removed" in error for error in catalog_errors(data))


def test_floor_test_must_stay_attached_to_its_original_scenario():
    catalog = load_catalog()
    original_id = "R08-e23-readback"
    original_node = REQUIRED_TESTS[original_id]
    items = {item["scenario_id"]: item for item in catalog["contracts"]}
    items[original_id]["tests"] = [REQUIRED_TESTS["R05-approved-shipment-export"]]
    items["R05-approved-shipment-export"]["tests"].append(original_node)
    assert f"required test removed: {original_id} {original_node}" in catalog_errors(catalog)


@pytest.mark.parametrize("result", ["pass", "missing", "skipped", "backend_skipped"])
def test_new_required_scenario_uses_the_same_nodes_for_execution_and_receipts(
    tmp_path, monkeypatch, capsys, result
):
    body = _passing_pair()
    catalog = load_catalog()
    node = "tests/test_new_contract.py::test_business_receipt"
    scenario_id = "R-new-business-receipt"
    template = catalog["contracts"][0]
    catalog["contracts"].extend(
        [
            {**template, "scenario_id": scenario_id, "required_for_merge": True, "tests": [node]},
            {
                **template,
                "scenario_id": "R-optional",
                "required_for_merge": False,
                "tests": ["tests/test_optional.py::test_optional"],
            },
        ]
    )
    monkeypatch.setattr(business_gate, "load_catalog", lambda: catalog)
    assert business_gate.main(["test-nodes"]) == 0
    selected = capsys.readouterr().out.splitlines()
    assert selected.count(node) == 1
    assert "tests/test_optional.py::test_optional" not in selected

    if result != "missing":
        detail = "<skipped/>" if result == "skipped" else ""
        body += _case("tests.test_new_contract", "test_business_receipt", detail)
    _write(tmp_path, body)
    kwargs = {"source_sha": "a" * 40, "run_id": "9", "run_attempt": "1"}
    if result in {"missing", "skipped"}:
        with pytest.raises(ValueError, match=f"{scenario_id}: NOT RUN"):
            ci_gate(tmp_path, backend="ran", **kwargs)
    else:
        backend = "skipped" if result == "backend_skipped" else "ran"
        evidence = ci_gate(tmp_path, backend=backend, **kwargs)
        statuses = {item["scenario_id"]: item["status"] for item in evidence["scenarios"]}
        assert statuses[scenario_id] == ("NOT APPLICABLE" if backend == "skipped" else "PASS")
        assert "R-optional" not in statuses


def test_duplicate_result_cannot_override_previous_failure():
    failed = {"scenario_id": "example", "status": "FAIL", "attempts": []}
    passing = {"scenario_id": "example", "status": "PASS", "attempts": [{"status": "PASS"}]}
    evidence = {
        "source_sha": "abc",
        "run_id": "9",
        "run_attempt": "1",
        "execution_environment": "test",
        "data_version": "fixture",
        "scenarios": [failed, passing],
    }
    assert "example: duplicate scenario result" in validate(
        evidence, expected_sha="abc", required_ids=("example",), allow_not_applicable=False
    )


def test_one_passing_child_does_not_complete_the_requirement():
    rollup = requirement_rollup(
        {
            "contracts": [
                {
                    "requirement_id": "RX",
                    "scenario_id": "RX-done",
                    "tests": ["tests/a.py::test_a"],
                    "boundary": {"execution": "real"},
                    "known_defects": [],
                },
                {
                    "requirement_id": "RX",
                    "scenario_id": "RX-open",
                    "tests": [],
                    "boundary": {"execution": "NOT RUN"},
                    "known_defects": [],
                },
            ]
        }
    )
    assert rollup["RX"] == "NOT RUN"


def test_floor_from_main_rejects_a_shrunk_required_set():
    assert (
        floor_errors(
            {
                "required_scenarios": list(MINIMUM_REQUIRED),
                "required_tests": dict(REQUIRED_TESTS),
            }
        )
        == []
    )
    errors = floor_errors(
        {
            "required_scenarios": ["R08-e23-readback", "not-in-this-change"],
            "required_tests": {
                **REQUIRED_TESTS,
                "R08-e23-readback": "tests/other.py::test_other",
            },
        }
    )
    assert any("not-in-this-change" in error for error in errors)
    assert any("tests/other.py::test_other" in error for error in errors)


def test_passed_junit_is_accepted(tmp_path: Path):
    body = _passing_pair()
    evidence = _evidence([_write(tmp_path, body)])
    assert _validate(evidence) == []


def test_missing_required_result_is_rejected(tmp_path: Path):
    evidence = _evidence([_write(tmp_path, "<testcase classname='other' name='other'/>")])
    errors = _validate(evidence)
    assert any("NOT RUN is not PASS" in error for error in errors)
    absent = dict(evidence)
    absent["scenarios"] = []
    assert any("no result" in error for error in _validate(absent))


@pytest.mark.parametrize("name", SALES_CASES)
def test_sales_recovery_node_cannot_be_removed_from_catalog(name):
    node_id = f"tests/test_application/test_sales_closed_loop_restart.py::{name}"
    assert node_id in REQUIRED_TESTS.values()
    data = load_catalog()
    for item in data["contracts"]:
        item["tests"] = [test for test in item["tests"] if test != node_id]
    assert any(
        error.startswith("required test removed:") and node_id in error
        for error in catalog_errors(data)
    )


@pytest.mark.parametrize("name", SALES_CASES)
@pytest.mark.parametrize("fault", ["missing", "skipped"])
def test_sales_recovery_requires_every_original_parameter(tmp_path: Path, name, fault):
    """Validator fixtures cannot stand in for any omitted real business case."""
    body = _passing_pair()
    for sales_case in SALES_CASES:
        case = _case(SALES_CLASS, sales_case)
        if case not in body:
            body += case
    replacement = "" if fault == "missing" else _case(SALES_CLASS, name, "<skipped/>")
    body = body.replace(_case(SALES_CLASS, name), replacement)
    _write(tmp_path, body)
    with pytest.raises(ValueError, match="R07-sales-.*NOT RUN"):
        ci_gate(tmp_path, source_sha="a" * 40, run_id="9", run_attempt="1", backend="ran")


def test_wrong_sha_skip_and_retry_cover_are_rejected(tmp_path: Path):
    failed = (
        _case(CLASSNAME, NAME, "<failure message='len(after) == 1'>assert 2 == 1</failure>")
        + _case(CLASSNAME, NAME)
        + _case(EXPORT_CLASS, EXPORT_NAME)
    )
    evidence = _evidence([_write(tmp_path, failed)])
    errors = _validate(evidence, expected_sha="wrong")
    assert any("source sha" in error for error in errors)
    assert any("FAIL is not PASS" in error for error in errors)
    covered = dict(evidence)
    covered["source_sha"] = "abc"
    covered["scenarios"] = [
        {
            "scenario_id": "R08-e23-readback",
            "status": "PASS",
            "attempts": [
                {"n": 1, "status": "FAIL", "failure": "assert 2 == 1"},
                {"n": 2, "status": "PASS", "failure": ""},
            ],
        },
        {
            "scenario_id": "R05-approved-shipment-export",
            "status": "PASS",
            "attempts": [{"n": 1, "status": "PASS", "failure": ""}],
        },
    ]
    assert any("PASS hides" in error for error in _validate(covered))

    skipped = _case(CLASSNAME, NAME, "<skipped message='skip'/>") + _case(EXPORT_CLASS, EXPORT_NAME)
    skipped_evidence = _evidence([_write(tmp_path / "skip", skipped)])
    assert any("NOT RUN" in error for error in _validate(skipped_evidence))


def test_damaged_evidence_and_blocked_are_rejected():
    damaged = _validate({"source_sha": "abc"})
    assert any("scenarios missing" in error for error in damaged)
    blocked = {
        "source_sha": "abc",
        "scenarios": [
            {"scenario_id": scenario_id, "status": "BLOCKED", "attempts": []}
            for scenario_id in MINIMUM_REQUIRED
        ],
    }
    assert any("BLOCKED" in error for error in _validate(blocked))


def test_evidence_without_run_binding_is_rejected(tmp_path: Path):
    evidence = _evidence([_write(tmp_path, _passing_pair())])
    evidence["run_id"] = ""
    evidence["data_version"] = ""
    errors = _validate(evidence)
    assert any("run_id is not bound" in error for error in errors)
    assert any("data_version is not bound" in error for error in errors)


def test_ci_gate_blocks_when_the_shard_never_started(tmp_path: Path):
    with pytest.raises(ValueError, match="no junit"):
        ci_gate(tmp_path, source_sha="a" * 40, run_id="9", run_attempt="1", backend="ran")


def test_ci_gate_records_not_applicable_when_backend_is_skipped():
    evidence = ci_gate(
        Path("missing"), source_sha="a" * 40, run_id="local", run_attempt="1", backend="skipped"
    )
    assert evidence["scenarios"][0]["status"] == "NOT APPLICABLE"


def test_a_lookalike_name_is_not_the_required_node(tmp_path: Path):
    body = ""
    for node_id in REQUIRED_TESTS.values():
        module, _, name = node_id.partition("::")
        body += _case(module[:-3].replace("/", "."), name + "_other")
        if "[" in name:
            body += _case(module[:-3].replace("/", "."), name.split("[", 1)[0])
    evidence = _evidence([_write(tmp_path, body)])
    assert all(item["status"] == "NOT RUN" for item in evidence["scenarios"])
    with pytest.raises(ValueError, match="NOT RUN"):
        ci_gate(tmp_path, source_sha="a" * 40, run_id="9", run_attempt="1", backend="ran")


def test_short_sha_is_rejected(tmp_path: Path):
    _write(tmp_path, _passing_pair())
    with pytest.raises(ValueError, match="40 lowercase hex"):
        ci_gate(tmp_path, source_sha="abc", run_id="9", run_attempt="1", backend="ran")


def test_broken_xml_is_rejected(tmp_path: Path):
    shard = tmp_path / "backend-shard-1-1"
    shard.mkdir(parents=True)
    (shard / "full.xml").write_text("<testsuite>", encoding="utf-8")
    with pytest.raises(ET.ParseError):
        ci_gate(tmp_path, source_sha="a" * 40, run_id="9", run_attempt="1", backend="ran")


def test_r08_readback_fails_when_recovery_inserts_again(monkeypatch):
    import app.application.agent_orchestrator.tool_permission as permissions

    real = permissions.begin_idempotent_replay

    def drop_replay(*args, **kwargs):
        key, _replay = real(*args, **kwargs)
        return key, None

    monkeypatch.setattr(permissions, "begin_idempotent_replay", drop_replay)
    with pytest.raises(AssertionError) as caught:
        test_e23_kill_after_commit_returns_the_same_row()
    message = str(caught.value)
    folded = message.encode("utf-8", "backslashreplace").decode("unicode_escape")
    assert "客户名称已存在" in message or "客户名称已存在" in folded
    monkeypatch.undo()
    test_e23_kill_after_commit_returns_the_same_row()


@pytest.mark.parametrize(
    ("cases", "outcome", "expected"),
    [
        (REVISION_CASES, "", "PASS"),
        (REVISION_CASES[:1], "", "NOT RUN"),
        ((REVISION_CASES[0],) * 5, "", "NOT RUN"),
        ((), "", "NOT RUN"),
        (REVISION_CASES, "<skipped/>", "NOT RUN"),
        (REVISION_CASES, "<failure message='boom'/>", "FAIL"),
    ],
)
def test_revision_approval_receipt_requires_every_parameter(tmp_path, cases, outcome, expected):
    base = REQUIRED_TESTS["R03-confirm-binding"]
    module, name = base.split("::")
    classname = module[:-3].replace("/", ".")
    # A bare JUnit row and repeated successful cases cannot replace a missing revision.
    body = _case(classname, name)
    body += "".join(
        _case(classname, f"{name}[{case}]", outcome if index == 0 else "")
        for index, case in enumerate(cases)
    )
    report = _evidence([_write(tmp_path, body)])
    scenario = next(
        row for row in report["scenarios"] if row["scenario_id"] == "R03-confirm-binding"
    )
    assert scenario["status"] == expected
    if expected == "PASS":
        assert len(scenario["attempts"]) == len(REVISION_CASES)


@pytest.mark.parametrize(
    ("suffix", "detail", "expected"),
    [
        ("", "<error/>", "FAIL"),
        ("[new-case]", "", "PASS"),
        ("[new-case]", "<failure/>", "FAIL"),
        ("[new-case]", "<skipped/>", "NOT RUN"),
    ],
)
def test_parameter_matrix_keeps_additional_junit_outcomes(tmp_path, suffix, detail, expected):
    base = REQUIRED_TESTS["R03-confirm-binding"]
    module, name = base.split("::")
    classname = module[:-3].replace("/", ".")
    body = "".join(_case(classname, f"{name}[{case}]") for case in REVISION_CASES)
    body += _case(classname, name + suffix, detail)
    report = _evidence([_write(tmp_path, body)])
    scenario = next(
        row for row in report["scenarios"] if row["scenario_id"] == "R03-confirm-binding"
    )
    assert scenario["status"] == expected


def test_unlisted_parameter_cannot_replace_required_revision(tmp_path):
    module, name = REQUIRED_TESTS["R03-confirm-binding"].split("::")
    classname = module[:-3].replace("/", ".")
    body = "".join(_case(classname, f"{name}[{case}]") for case in (*REVISION_CASES[:-1], "extra"))
    scenario = next(
        row
        for row in _evidence([_write(tmp_path, body)])["scenarios"]
        if row["scenario_id"] == "R03-confirm-binding"
    )
    assert scenario["status"] == "NOT RUN"
    assert sum(row["status"] == "PASS" for row in scenario["attempts"]) == 5


def test_parameters_without_floor_preserve_existing_attempts(tmp_path):
    classname, name = "tests.test_other", "test_read"
    body = _case(classname, name + "[first]") + _case(classname, name + "[second]")
    attempts = business_gate.junit_attempts(
        [_write(tmp_path, body)], f"tests/test_other.py::{name}"
    )
    assert [item["status"] for item in attempts] == ["PASS", "PASS"]


def test_parent_floor_rejects_removing_a_required_revision():
    parent = {
        "required_scenarios": ["R03-confirm-binding"],
        "required_tests": {"R03-confirm-binding": REQUIRED_TESTS["R03-confirm-binding"]},
        "required_parameters": {"R03-confirm-binding": [*REVISION_CASES, "older-required-case"]},
    }
    assert any("older-required-case" in error for error in floor_errors(parent))


def test_required_nodes_use_the_explicit_parent_floor_and_catalog():
    floor = {"required_tests": {"parent": "tests/test_parent.py::test_original"}}
    data = {
        "contracts": [
            {
                "scenario_id": "parent",
                "tests": [
                    "tests/test_extra.py::test_isolated",
                    "tests/test_parent.py::test_original",
                    None,
                    "tests/test_extra.py::test_isolated",
                ],
            },
            {"scenario_id": "optional", "tests": ["tests/test_other.py::test_other"]},
        ]
    }
    assert required_node_ids(data, floor=floor) == {
        "parent": [
            "tests/test_parent.py::test_original",
            "tests/test_extra.py::test_isolated",
        ]
    }


@pytest.mark.parametrize(
    "node",
    [
        "tests/test_application/test_employee_handoff_e25.py::test_cross_tenant_handoff_is_blocked",
        "tests/test_application/test_agent_tool_acceptance_effects.py::test_cross_tenant_rows_tools_and_concurrent_codes_stay_isolated",
    ],
)
@pytest.mark.parametrize("fault", ["missing", "skipped"])
def test_tenant_scope_requires_every_catalog_control(tmp_path, node, fault):
    path, name = node.split("::")
    classname = path[:-3].replace("/", ".")
    case = _case(classname, name)
    body = _passing_pair()
    assert case in body
    _write(
        tmp_path,
        body.replace(case, "" if fault == "missing" else _case(classname, name, "<skipped/>")),
    )
    with pytest.raises(ValueError, match="R10-tenant-scope: NOT RUN"):
        ci_gate(tmp_path, source_sha="a" * 40, run_id="9", run_attempt="1", backend="ran")
