"""Offline dashboard contract verification: real originals and rejection controls."""

import hashlib
import importlib.util
from pathlib import Path

import pytest


def _module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


XC = Path(__file__).resolve().parents[2]
contract = _module("dashboard_contract", XC / "scripts/ci/fetch_dashboard_contract.py")
sync = _module("sync_time_rail", XC / "scripts/dev/sync_time_rail_workflow_graph.py")


def test_versioned_public_contract_exact_bytes(tmp_path):
    contract.stage_dashboard_contract(tmp_path)
    for relative, digest in contract.FILES.items():
        assert hashlib.sha256((tmp_path / relative).read_bytes()).hexdigest() == digest
        assert (tmp_path / relative).read_bytes() == (contract.CONTRACT_ROOT / relative).read_bytes()


@pytest.mark.parametrize("failure", ["missing", "corrupt", "symlink"])
def test_incomplete_or_untrusted_contract_never_stages_partial(monkeypatch, tmp_path, failure):
    source = tmp_path / "source"
    source.mkdir()
    output = tmp_path / "output"
    monkeypatch.setattr(contract, "CONTRACT_ROOT", source)
    expected = hashlib.sha256(b"approved").hexdigest()
    monkeypatch.setattr(contract, "FILES", {"first": expected, "second": expected})
    (source / "first").write_bytes(b"approved")
    if failure == "corrupt":
        (source / "second").write_bytes(b"modified")
    elif failure == "symlink":
        (source / "second").symlink_to(source / "first")

    with pytest.raises(ValueError):
        contract.stage_dashboard_contract(output)
    assert not output.exists()


def test_graph_sync_refuses_legacy_checkout(monkeypatch, tmp_path):
    monkeypatch.delenv("XCAGI_DASHBOARD_ASSETS_ROOT", raising=False)
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(tmp_path))
    monkeypatch.setattr(sync, "OUT_JSON", tmp_path / "output.json")
    assert sync.main() == 1
    assert not sync.OUT_JSON.exists()


def test_graph_sync_uses_explicit_staging_directory(monkeypatch, tmp_path):
    import shutil
    import json

    if not shutil.which("node"):
        pytest.skip("Node.js is required for the original extractor")
    staging = tmp_path / "staging"
    source = staging / sync.GRAPH_SOURCE
    source.parent.mkdir(parents=True)
    source.write_text(
        "const CENTER_ID = 'hub';\n"
        "const NODES = [{id: 'a', label: 'A'}];\n"
        "const FLOW_EDGES = [['a', 'hub']];\n"
        "const PHASE_COLORS = {a: '#fff'};\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("XCAGI_DASHBOARD_ASSETS_ROOT", str(staging))
    monkeypatch.setattr(sync, "OUT_JSON", tmp_path / "output.json")
    assert sync.main() == 0
    assert sync.OUT_JSON.read_bytes() == (staging / sync.GRAPH_COPY).read_bytes()
    result = json.loads(sync.OUT_JSON.read_text(encoding="utf-8"))
    assert result["source"] == sync.GRAPH_SOURCE
    assert result["edges"] == [{"from": "a", "to": "hub"}]
