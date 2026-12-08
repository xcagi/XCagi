"""Behavior checks for the actual module and its paired worker (no live data)."""

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


audit = load("mods/tools/xcagi-data-key-audit/backend/audit.py", "business_key_audit").audit


def test_composite_keys_and_missing_without_echoing_values():
    payload = {"csv_text": "id,site,name\n001,A,x\n001,A,y\n1,A,z\n001,B,q\n ,B,r\n", "key_columns": ["id", "site"]}
    result = audit(payload)
    assert result["record_count"] == 5
    assert result["duplicate_groups"] == [[1, 2]]
    assert result["missing_key_records"] == [5]
    assert result["duplicate_record_count"] == 2
    assert result["verdict"] == "review_required"
    assert not result["source_modified"]
    assert len(result["source_sha256"]) == 64
    assert result == audit(payload)


def test_quoted_multiline_bom_and_leading_zeros():
    result = audit({"csv_text": '\ufeffid,note\r\n001,"a\nb"\r\n1,c\r\n', "key_columns": ["id"]})
    assert result["record_count"] == 2
    assert result["verdict"] == "pass"


@pytest.mark.parametrize("raw,keys", [
    ("id,id\n1,2", ["id"]),
    ("id,name\n1", ["id"]),
    ('id,name\n1,"open', ["id"]),
    ("id\n1", ["missing"]),
    ("id\n", ["id"]),
    ("id\n1", ["id", "id"]),
    ("id\n" + "1\n" * 2001, ["id"]),
    ("id\n" + "x" * 200000, ["id"]),
])
def test_invalid_or_oversized_input_fails_closed(raw, keys):
    with pytest.raises(ValueError):
        audit({"csv_text": raw, "key_columns": keys})


def test_employee_calls_module_and_reports_failure(monkeypatch):
    from app.mod_sdk import data_key_audit

    monkeypatch.setattr(data_key_audit, "run_installed", audit)
    worker = load("mods/_employees/data-key-audit-employee/backend/employees/data_key_audit_employee.py", "business_key_worker")
    payload = {"csv_text": "id\n1\n1", "key_columns": ["id"]}
    result = worker.run(payload, {})
    assert result["ok"] and result["items"] == [audit(payload)]
    assert result["warnings"]

    def unavailable(_):
        raise PermissionError("not installed")

    monkeypatch.setattr(worker, "run_installed", unavailable)
    assert worker.run(payload, {})["ok"] is False
