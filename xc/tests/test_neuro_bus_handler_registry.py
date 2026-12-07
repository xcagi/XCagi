from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
MOD_DIR = REPO / "mods" / "bridge" / "xcagi-neuro-bus-bridge"


def test_handler_catalog_has_core_domains():
    data = json.loads(
        (MOD_DIR / "config" / "neuro_handler_catalog.json").read_text(encoding="utf-8")
    )
    ids = {h["domain_id"] for h in data.get("handlers", []) if isinstance(h, dict)}
    assert "product" in ids
    assert "shipment" in ids
    managed = {
        h["domain_id"]
        for h in data.get("handlers", [])
        if isinstance(h, dict) and h.get("managed_by") == "domain_registry"
    }
    assert {"order", "customer", "payment", "wechat"}.issubset(managed)


def test_handler_providers_list_specs():
    from app.infrastructure.mods.mod_manager import import_mod_backend_py

    mod = import_mod_backend_py(str(MOD_DIR), "xcagi-neuro-bus-bridge", "handler_providers")
    specs = mod.list_handler_specs()
    assert len(specs) >= 5
    assert any(s["domain_id"] == "shipment" for s in specs)


def test_handlers_via_mod_env(monkeypatch):
    from app.mod_sdk.neuro_bus_handler_registry import is_neuro_bus_handlers_via_mod_enabled

    monkeypatch.setenv("XCAGI_NEURO_BUS_HANDLERS_VIA_MOD", "1")
    assert is_neuro_bus_handlers_via_mod_enabled() is True


def test_list_neuro_bus_handler_registry():
    from app.mod_sdk.neuro_bus_handler_registry import list_neuro_bus_handler_registry

    reg = list_neuro_bus_handler_registry()
    assert reg.get("mod_id") == "xcagi-neuro-bus-bridge"
    assert "catalog" in reg


class _FakeBus:
    def __init__(self):
        self.subscriptions = []

    def subscribe(self, event_type, handler, *args, **kwargs):
        self.subscriptions.append(event_type)


def test_register_all_domain_handlers_registers_existing_modules():
    from app.infrastructure.mods.mod_manager import import_mod_backend_py

    mod = import_mod_backend_py(str(MOD_DIR), "xcagi-neuro-bus-bridge", "handler_providers")
    bus = _FakeBus()
    result = mod.register_all_domain_handlers(bus)
    assert result.get("handler_count", 0) >= 5
    assert "product" in result.get("registered", [])
    assert "shipment" in result.get("registered", [])
    assert result.get("errors") == []
    assert {"order", "customer", "payment", "wechat"}.issubset(
        set(result.get("domain_managed", []))
    )


@pytest.mark.parametrize("handlers", [False, True])
@pytest.mark.parametrize(
    ("disable", "enable", "installed", "manifest_flag", "expected"),
    [
        (" TRUE ", "1", True, True, False),
        ("YeS", None, True, True, False),
        ("on", "on", False, False, False),
        ("0", "YeS", False, False, True),
        ("", " TRUE ", False, False, True),
        (None, None, True, True, True),
        ("false", "0", True, True, True),
        (None, None, False, True, False),
        (None, None, True, False, False),
        ("unexpected", "  ", True, "true", False),
        (None, None, True, 1, False),
    ],
)
def test_neuro_bus_shared_deployment_flags(
    monkeypatch, handlers, disable, enable, installed, manifest_flag, expected
):
    from app.mod_sdk import neuro_bus_compat as facade
    from app.mod_sdk import neuro_bus_handler_registry as registry

    module = registry if handlers else facade
    disable_key = (
        "XCAGI_DISABLE_NEURO_BUS_HANDLERS_MOD" if handlers else "XCAGI_DISABLE_NEURO_BUS_MOD"
    )
    enable_key = (
        "XCAGI_NEURO_BUS_HANDLERS_VIA_MOD" if handlers else "XCAGI_NEURO_BUS_VIA_MOD"
    )
    manifest_key = "neuro_bus_handlers_via_mod" if handlers else "neuro_bus_facade"
    for key, value in ((disable_key, disable), (enable_key, enable)):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)
    monkeypatch.setattr(facade, "is_neuro_bus_mod_installed", lambda: installed)
    monkeypatch.setattr(module, "_read_manifest", lambda: {"config": {manifest_key: manifest_flag}})
    fn = (
        registry.is_neuro_bus_handlers_via_mod_enabled
        if handlers
        else facade.is_neuro_bus_via_mod_enabled
    )
    assert fn() is expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (
            b'{"config":{"neuro_bus_handlers_via_mod":true}}',
            {"config": {"neuro_bus_handlers_via_mod": True}},
        ),
        (b"[]", {}),
        (b"null", {}),
        (b"1", {}),
        (b"{", {}),
        (b"\xff", {}),
        (b"{}", {}),
        (None, {}),
    ],
)
def test_neuro_bus_shared_manifest_reader(tmp_path, monkeypatch, payload, expected):
    from app.mod_sdk import neuro_bus_compat as facade
    from app.mod_sdk import neuro_bus_handler_registry as registry

    monkeypatch.setattr(facade, "_resolve_mod_dir", lambda: tmp_path)
    if payload is not None:
        (tmp_path / "manifest.json").write_bytes(payload)
    assert registry._read_manifest is facade._read_manifest
    assert registry._read_manifest() == expected


def test_neuro_bus_shared_manifest_reader_missing_directory(monkeypatch):
    from app.mod_sdk import neuro_bus_compat as facade
    from app.mod_sdk import neuro_bus_handler_registry as registry

    monkeypatch.setattr(facade, "_resolve_mod_dir", lambda: None)
    assert registry._read_manifest() == {}


def test_neuro_bus_shared_manifest_reader_propagates_programming_error(monkeypatch):
    from app.mod_sdk import neuro_bus_compat as facade
    from app.mod_sdk import neuro_bus_handler_registry as registry

    def fail():
        raise RuntimeError("unexpected resolver failure")

    monkeypatch.setattr(facade, "_resolve_mod_dir", fail)
    with pytest.raises(RuntimeError, match="unexpected resolver failure"):
        registry._read_manifest()
