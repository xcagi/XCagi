"""Status contract: importable dependencies are not a strategic approval."""

import asyncio
import hashlib
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest


@pytest.fixture
def auditor():
    host = Path(__file__).resolve().parents[2]
    owner = host / "mods_admin/_employees/test-qa-runner/management_skills/change-request-auditor"
    contract = json.loads((owner / "contract.json").read_text(encoding="utf-8"))
    path = host / "mods/employees/store-change-request-auditor/backend/employees" / (contract["module"] + ".py")
    assert contract["id"] == "test-qa-runner"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == contract["module_sha256"]
    spec = importlib.util.spec_from_file_location("auditor_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _dependency(monkeypatch, parent, child, attribute):
    package = ModuleType(parent)
    package.__path__ = []
    module = ModuleType(f"{parent}.{child}")
    setattr(module, attribute, lambda *args, **kwargs: pytest.fail("status must not execute review"))
    monkeypatch.setitem(sys.modules, parent, package)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return module


def test_help_survives_missing_engine(auditor, monkeypatch):
    monkeypatch.setitem(sys.modules, "retort_engine", None)
    monkeypatch.setitem(sys.modules, "retort_engine.pr_review", None)
    result = asyncio.run(auditor.run({"action": "help"}, {}))
    assert result["ok"] is True
    assert "已就绪" not in result["summary"]


def test_status_missing_retort_is_blocked(auditor, monkeypatch):
    monkeypatch.setitem(sys.modules, "retort_engine.pr_review", None)
    result = asyncio.run(auditor.run({"action": "status"}, {}))
    assert result["ok"] is False
    assert result["error"].startswith("strategic_review_dependency_unavailable:")
    assert result["meta"]["action"] == "status"


def test_status_missing_council_is_blocked(auditor, monkeypatch):
    _dependency(monkeypatch, "retort_engine", "pr_review", "parse_unified_diff")
    monkeypatch.setitem(sys.modules, "modstore_server.strategic_council", None)
    result = asyncio.run(auditor.run({"action": "status"}, {}))
    assert result["ok"] is False
    assert result["error"].startswith("strategic_review_dependency_unavailable:")


def test_status_non_callable_dependency_is_blocked(auditor, monkeypatch):
    module = _dependency(monkeypatch, "retort_engine", "pr_review", "parse_unified_diff")
    module.parse_unified_diff = None
    _dependency(monkeypatch, "modstore_server", "strategic_council", "build_strategic_council_receipt")
    result = asyncio.run(auditor.run({"action": "status"}, {}))
    assert result["ok"] is False
    assert result["error"] == "strategic_review_dependency_unavailable:TypeError"


def test_status_importable_dependencies_do_not_claim_approval(auditor, monkeypatch):
    _dependency(monkeypatch, "retort_engine", "pr_review", "parse_unified_diff")
    _dependency(monkeypatch, "modstore_server", "strategic_council", "build_strategic_council_receipt")
    result = asyncio.run(auditor.run({"action": "status"}, {}))
    assert result["ok"] is True
    assert result["error"] == ""
    assert "尚未验证" in result["summary"]
    assert result["items"] == []
