from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[1]
MOD_DIR = REPO / "mods" / "bridge" / "xcagi-neuro-bus-bridge"


def test_neuro_bus_manifest_facade_flag():
    data = json.loads((MOD_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert data.get("config", {}).get("neuro_bus_facade") is True
    assert data.get("config", {}).get("neuro_bus_handlers_via_mod") is True
    assert (MOD_DIR / "config" / "neuro_handler_catalog.json").is_file()
    assert (MOD_DIR / "backend" / "handler_providers.py").is_file()


def test_neuro_bus_blueprints_delegate():
    text = (MOD_DIR / "backend" / "blueprints.py").read_text(encoding="utf-8")
    assert "/neurobus/health" in text
    assert "/events/publish" in text
    assert "/handlers/registry" in text
    assert "get_neurobus_health" in text


def test_list_neuro_bus_facade_registry(monkeypatch):
    from app.mod_sdk import neuro_bus_compat as nbc

    monkeypatch.setattr(nbc, "is_neuro_bus_via_mod_enabled", lambda: True)
    data = nbc.list_neuro_bus_facade_registry()
    from tests.mod_sdk_expectations import MOD_FACADE_EXECUTION_PATHS, NEURO_BUS_PHASES

    assert data.get("execution_path") in MOD_FACADE_EXECUTION_PATHS
    assert data.get("phase") in NEURO_BUS_PHASES
    assert "POST /events/publish" in (data.get("endpoints") or [])


@pytest.mark.parametrize(
    "registry,disk,source,expected,calls",
    [
        ("valid", "valid", True, "registered", ["registry"]),
        ("missing", "valid", True, "disk", ["registry", "disk"]),
        ("none", "valid", True, "disk", ["registry", "disk"]),
        ("empty", "valid", True, "disk", ["registry", "disk"]),
        ("missing", "missing", True, "source", ["registry", "disk", "source"]),
        ("none", "none", False, None, ["registry", "disk", "source"]),
        ("error", "valid", True, "source", ["registry", "source"]),
        ("none", "error", True, "source", ["registry", "disk", "source"]),
    ],
)
def test_neuro_bus_resolver_priority(tmp_path, monkeypatch, registry, disk, source, expected, calls):
    from app.infrastructure.mods import mod_manager
    from app.mod_sdk import mod_views_compat, neuro_bus_compat, neuro_bus_handler_registry

    for name in ("registered", "disk", "source", "missing"):
        directory = tmp_path / name
        directory.mkdir()
        if name != "missing":
            (directory / "manifest.json").write_text("{}", encoding="utf-8")

    observed = []
    mod_id = neuro_bus_compat.NEURO_BUS_BRIDGE_MOD_ID

    def get_mod(mid):
        assert mid == mod_id
        observed.append("registry")
        if registry == "error":
            raise OSError("registry unavailable")
        return {
            "valid": SimpleNamespace(mod_path=tmp_path / "registered"),
            "missing": SimpleNamespace(mod_path=tmp_path / "missing"),
            "empty": SimpleNamespace(mod_path=""),
            "none": None,
        }[registry]

    def resolve_disk(mid):
        assert mid == mod_id
        observed.append("disk")
        if disk == "error":
            raise OSError("disk unavailable")
        return {"valid": tmp_path / "disk", "missing": tmp_path / "missing", "none": None}[disk]

    def resolve_source(mid):
        assert mid == mod_id
        observed.append("source")
        return tmp_path / "source" if source else None

    manager = SimpleNamespace(get_mod=get_mod, resolve_mod_directory=resolve_disk)
    monkeypatch.setattr(mod_manager, "get_mod_manager", lambda: manager)
    monkeypatch.setattr(mod_views_compat, "mod_source_dir", resolve_source)

    assert neuro_bus_handler_registry._resolve_mod_dir is neuro_bus_compat._resolve_mod_dir
    assert neuro_bus_compat._resolve_mod_dir() == (tmp_path / expected if expected else None)
    assert observed == calls


def test_neuro_bus_resolver_preserves_programming_error(monkeypatch):
    from app.infrastructure.mods import mod_manager
    from app.mod_sdk import neuro_bus_compat

    def fail():
        raise RuntimeError("unexpected registry failure")

    monkeypatch.setattr(mod_manager, "get_mod_manager", fail)
    with pytest.raises(RuntimeError, match="unexpected registry failure"):
        neuro_bus_compat._resolve_mod_dir()
