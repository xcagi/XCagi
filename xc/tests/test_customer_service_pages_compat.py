from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
MOD_DIR = REPO / "mods" / "bridge" / "xcagi-customer-service-bridge"


def test_customer_service_manifest_pages():
    from tests.mod_presence import skip_if_bridge_mod_absent

    skip_if_bridge_mod_absent("xcagi-customer-service-bridge")
    data = json.loads((MOD_DIR / "manifest.json").read_text(encoding="utf-8"))
    assert data.get("config", {}).get("customer_service_pages_via_mod") is True
    assert (MOD_DIR / "frontend" / "routes.js").is_file()


def test_customer_service_mod_init_accepts_manager_call():
    import inspect

    from tests.mod_presence import skip_if_bridge_mod_absent

    skip_if_bridge_mod_absent("xcagi-customer-service-bridge")
    from app.mod_sdk.mods_bus import import_mod_backend_py

    module = import_mod_backend_py(str(MOD_DIR), "xcagi-customer-service-bridge", "blueprints")
    init_fn = module.mod_init
    sig = inspect.signature(init_fn)
    params = list(sig.parameters.values())
    optional = not params or all(p.default is not inspect.Parameter.empty for p in params)
    assert optional, "mod_init must be callable with zero args from ModManager"
    init_fn()
    init_fn(mod_id="xcagi-customer-service-bridge")


def test_list_customer_service_pages_registry():
    from app.mod_sdk.customer_service_pages_compat import list_customer_service_pages_registry

    reg = list_customer_service_pages_registry()
    assert reg.get("page_count") == 2
    assert "/enterprise-customer-service" in reg.get("host_pages", [])


@pytest.mark.parametrize(
    ("disabled", "forced", "manifest_enabled", "expected", "reads_manifest"),
    [
        ("1", "on", True, False, False),
        (" YES ", "true", True, False, False),
        (" On ", None, True, False, False),
        ("false", " TRUE ", False, True, False),
        ("0", "1", False, True, False),
        ("", "yes", False, True, False),
        (None, None, True, True, True),
        (None, None, False, False, True),
        ("", " ", True, True, True),
        ("off", "false", False, False, True),
        ("2", "no", True, True, True),
        (None, None, None, False, True),
    ],
)
def test_customer_service_page_switch_precedence(
    monkeypatch, tmp_path, disabled, forced, manifest_enabled, expected, reads_manifest
):
    from app.mod_sdk import customer_service_pages_compat as compat
    from app.utils.deployment import env_flag

    assert compat._truthy_env is env_flag
    for key, value in (
        ("XCAGI_DISABLE_CUSTOMER_SERVICE_PAGES_MOD", disabled),
        ("XCAGI_CUSTOMER_SERVICE_PAGES_VIA_MOD", forced),
    ):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, value)

    if manifest_enabled is not None:
        (tmp_path / "manifest.json").write_text(
            json.dumps({"config": {"customer_service_pages_via_mod": manifest_enabled}}),
            encoding="utf-8",
        )
    calls = []

    def resolve():
        calls.append("resolve")
        return tmp_path

    monkeypatch.setattr(compat, "_resolve_mod_dir", resolve)
    assert compat.is_customer_service_pages_via_mod_enabled() is expected
    assert calls == (["resolve"] if reads_manifest else [])


@pytest.mark.parametrize(
    ("registered", "disk", "source", "failure", "expected", "trace"),
    [
        (True, True, True, None, "registered", ["manager", "registered"]),
        (False, True, True, None, "disk", ["manager", "registered", "disk"]),
        (False, False, True, None, "source", ["manager", "registered", "disk", "source"]),
        (False, False, False, None, None, ["manager", "registered", "disk", "source"]),
        (False, True, True, "missing_meta", "disk", ["manager", "registered", "disk"]),
        (True, True, True, "manager", "source", ["manager", "source"]),
        (False, True, True, "disk", "source", ["manager", "registered", "disk", "source"]),
        (False, False, True, "programming", None, ["manager", "registered"]),
    ],
)
def test_customer_service_mod_directory_precedence(
    monkeypatch, tmp_path, registered, disk, source, failure, expected, trace
):
    from types import SimpleNamespace

    from app.infrastructure.mods import mod_manager
    from app.mod_sdk import customer_service_pages_compat as compat
    from app.mod_sdk import mod_views_compat

    paths = {name: tmp_path / name for name in ("registered", "disk", "source")}
    for name, has_manifest in zip(paths, (registered, disk, source), strict=True):
        paths[name].mkdir()
        if has_manifest:
            (paths[name] / "manifest.json").write_text("{}", encoding="utf-8")
    calls = []
    mod_id = compat.CUSTOMER_SERVICE_BRIDGE_MOD_ID

    def get_mod(requested_id):
        assert requested_id == mod_id
        calls.append("registered")
        if failure == "programming":
            raise RuntimeError("unexpected")
        if failure == "missing_meta":
            return None
        return SimpleNamespace(mod_path=str(paths["registered"]))

    def scan(requested_id):
        assert requested_id == mod_id
        calls.append("disk")
        if failure == "disk":
            raise OSError("unavailable")
        return str(paths["disk"])

    def get_manager():
        calls.append("manager")
        if failure == "manager":
            raise OSError("unavailable")
        return SimpleNamespace(get_mod=get_mod, resolve_mod_directory=scan)

    def source_dir(requested_id):
        assert requested_id == mod_id
        calls.append("source")
        return paths["source"] if source else None

    monkeypatch.setattr(mod_manager, "get_mod_manager", get_manager)
    monkeypatch.setattr(mod_views_compat, "mod_source_dir", source_dir)
    if failure == "programming":
        with pytest.raises(RuntimeError, match="unexpected"):
            compat._resolve_mod_dir()
    else:
        assert compat._resolve_mod_dir() == (paths[expected] if expected else None)
    assert calls == trace
