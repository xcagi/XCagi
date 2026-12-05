"""Observe dependency ordering and callback ownership through the public ModManager."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.infrastructure.mods import mod_manager
from app.infrastructure.mods.hooks import HookManager, get_hook_manager
from app.infrastructure.mods.registry import ModRegistry


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    root = tmp_path / "mods"
    manager = mod_manager.ModManager(str(root))
    registry = ModRegistry()
    monkeypatch.setattr(mod_manager, "get_mod_registry", lambda: registry)
    monkeypatch.setattr(manager, "all_mods_roots", lambda: [str(root)])
    monkeypatch.setattr(HookManager, "_instance", HookManager())
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(
        "app.enterprise.mod_entitlements.is_mod_visible_for_enterprise", lambda mid: mid != "hidden"
    )
    return root, manager


def _package(root: Path, mod_id: str, **manifest) -> Path:
    directory = root / mod_id
    directory.mkdir()
    (directory / "manifest.json").write_text(
        json.dumps({"id": mod_id, "name": mod_id, "version": "1", **manifest}),
        encoding="utf-8",
    )
    return directory


def test_load_all_resolves_transitive_dependencies_and_legacy_lists(runtime):
    root, manager = runtime
    _package(root, "consumer", primary=True, dependencies=["middle"])
    _package(root, "middle", dependencies={"provider": "*"})
    _package(root, "provider")

    assert manager.load_all_mods() == ["provider", "middle", "consumer"]
    assert manager.get_recent_load_failures() == []
    assert manager.load_all_mods() == ["provider", "middle", "consumer"]


def test_unresolved_dependencies_are_reported_once_and_independent_package_loads(runtime):
    root, manager = runtime
    _package(root, "cycle-a", dependencies=["cycle-b"])
    _package(root, "cycle-b", dependencies=["cycle-a"])
    _package(root, "denied-dependent", dependencies=["hidden"])
    _package(root, "hidden")
    _package(root, "missing-dependent", dependencies=["missing"])
    _package(root, "standalone")

    assert manager.load_all_mods() == ["standalone"]
    failures = manager.get_recent_load_failures()
    assert sorted((failure["mod_id"], failure["stage"]) for failure in failures) == [
        ("cycle-a", "dependencies"),
        ("cycle-b", "dependencies"),
        ("denied-dependent", "dependencies"),
        ("missing-dependent", "dependencies"),
    ]


def test_unload_and_reload_deliver_manifest_hook_once_per_active_owner(runtime):
    root, manager = runtime
    hooks = get_hook_manager()
    calls = []
    hooks.subscribe("change", lambda seen: seen.append("host"))
    for mod_id in ("audit", "report"):
        directory = _package(root, mod_id, hooks={"change": "events.on_change"})
        backend = directory / "backend"
        backend.mkdir()
        (backend / "events.py").write_text(
            f"def on_change(seen):\n    seen.append({mod_id!r})\n", encoding="utf-8"
        )
    assert manager.load_all_mods() == ["audit", "report"]
    hooks.trigger("change", calls)
    assert calls == ["host", "audit", "report"]
    calls.clear()

    assert manager.unload_mod("audit")
    assert manager.unload_mod("audit")
    hooks.trigger("change", calls)
    assert calls == ["host", "report"]
    calls.clear()

    assert manager.load_mod("audit")
    assert manager.load_mod("audit")
    hooks.trigger("change", calls)
    assert calls == ["host", "report", "audit"]


@pytest.mark.parametrize("fail", [True, False])
def test_dynamic_init_subscription_follows_its_mod(runtime, fail):
    root, manager = runtime
    directory = _package(root, "listener", backend={"entry": "entry", "init": "register"})
    backend = directory / "backend"
    backend.mkdir()
    (backend / "entry.py").write_text(
        "from app.infrastructure.mods.hooks import subscribe\n"
        "def receive(seen): seen.append('dynamic')\n"
        "def register():\n"
        "    subscribe('change', receive)\n"
        + ("    raise OSError('initialization interrupted')\n" if fail else ""),
        encoding="utf-8",
    )
    assert manager.load_mod("listener") is (not fail)
    calls = []
    get_hook_manager().trigger("change", calls)
    assert calls == ([] if fail else ["dynamic"])
    if not fail:
        assert manager.unload_mod("listener")
        calls.clear()
        get_hook_manager().trigger("change", calls)
        assert calls == []


def test_plugin_type_error_during_init_never_registers_a_working_plugin(runtime):
    root, manager = runtime
    directory = _package(root, "broken-init", backend={"entry": "entry", "init": "initialize"})
    backend = directory / "backend"
    backend.mkdir()
    (backend / "entry.py").write_text(
        "from app.infrastructure.mods.hooks import subscribe\n"
        "def initialize(app, mod_id):\n"
        "    subscribe('change', lambda seen: seen.append(mod_id))\n"
        "    raise TypeError('unusable plugin configuration')\n",
        encoding="utf-8",
    )
    assert manager.load_mod("broken-init") is False
    assert manager.get_mod("broken-init") is None
    assert manager.get_recent_load_failures()[0]["stage"] == "backend"
    assert "unusable plugin configuration" in manager.get_recent_load_failures()[0]["message"]
    calls = []
    get_hook_manager().trigger("change", calls)
    assert calls == []
