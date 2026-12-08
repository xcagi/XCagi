"""Verify host-owned industry route selection via the same entry used by installations."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI

from app.http.route_inventory import iter_effective_routes
from app.infrastructure.mods.mod_manager import ModManager, import_mod_backend_py
from app.infrastructure.mods.management.industry_entries import ENTRY
from app.infrastructure.mods.package import ModSignatureError
from tests.fixtures.industry_entry import installed_entry

MODS = Path(__file__).resolve().parents[2] / "mods/industry"
TECH = "software-information-industry"


def test_standalone_manager_import_resolves_declarative_entry():
    result = subprocess.run([
        sys.executable, "-c",
        "from app.infrastructure.mods.mod_manager import import_mod_backend_py; "
        "import sys; e = import_mod_backend_py(*sys.argv[1:]); assert callable(e.register_fastapi_routes)",
        str(MODS / TECH), TECH, ENTRY,
    ], cwd=MODS.parents[1], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.fixture
def technology(tmp_path):
    return Path(shutil.copytree(MODS / TECH, tmp_path / TECH))


def rewrite(path, **changes):
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc.update(changes)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")


@pytest.mark.parametrize("changes", [
    {"id": "unknown-industry"},
    {"industry": {"id": "通用"}},
    {"industry": {"id": []}},
    {"backend": {"entry": ENTRY, "init": "custom.py"}},
    {"hooks": {"on_load": "custom.py"}},
    {"business_contract": "custom.json"},
    {"business_contract": {}},
])
def test_rejects_unassigned_identity_or_backend_options(technology, changes):
    rewrite(technology / "manifest.json", **changes)
    with pytest.raises(ValueError):
        import_mod_backend_py(str(technology), changes.get("id", TECH), ENTRY)


@pytest.mark.parametrize("changes", [
    {"mod_id": "other-industry"}, {"industry_id": "通用"}, {"schema_version": 2},
])
def test_rejects_another_technology_contract(technology, changes):
    rewrite(technology / "config/business.json", **changes)
    with pytest.raises(ValueError, match="contract identity"):
        installed_entry(technology, TECH)


def test_technology_checks_fixed_local_contract_at_load_and_mount(technology, tmp_path):
    backend = technology / "backend"
    backend.mkdir(exist_ok=True)
    (backend / (ENTRY + ".py")).write_text('raise AssertionError("unexpected package import")')
    entry = installed_entry(technology, TECH)
    with pytest.raises(ValueError, match="identity mismatch"):
        entry.register_fastapi_routes(FastAPI(), "another-package")
    contract = technology / "config/business.json"
    outside = tmp_path / "untrusted.json"
    contract.rename(outside)
    with pytest.raises(ValueError, match="contract missing"):
        installed_entry(technology, TECH)
    contract.symlink_to(outside)
    with pytest.raises(ValueError, match="contract missing"):
        installed_entry(technology, TECH)
    with pytest.raises(ValueError, match="contract missing"):
        entry.register_fastapi_routes(FastAPI(), TECH)


@pytest.mark.parametrize(("mod_id", "business_route"), [
    ("chemical-materials-industry", "/material-plan"),
    ("food-beverage-industry", "/batch-evidence"),
    ("textile-apparel-industry", "/variant-plan"),
    ("pharma-medical-industry", "/evidence-gaps"),
    ("packaging-printing-industry", "/production-estimate"),
    ("home-furniture-industry", "/material-estimate"),
])
def test_manufacturing_keeps_specialized_operations_and_quantity_receipts(mod_id, business_route):
    app = FastAPI()
    installed_entry(MODS / mod_id, mod_id).register_fastapi_routes(app, mod_id)
    paths = {route.path for route in iter_effective_routes(app.routes)}
    prefix = f"/api/mod/{mod_id}"
    assert {prefix + business_route, prefix + "/handovers", prefix + "/handovers/{code}/receipts"} <= paths


def test_package_validator_checks_signature_and_declarative_contract(signed_runtime_mod, technology, monkeypatch):
    monkeypatch.setenv("XCAGI_REQUIRE_SIGNED_MODS", "1")
    manager = ModManager(mods_root=str(signed_runtime_mod.root))
    signed, _, _ = signed_runtime_mod.build_package(source=technology)
    valid, detail, info = manager.validate_mod_package(signed)
    assert valid, detail
    assert info["id"] == TECH
    unsigned, _, _ = signed_runtime_mod.build_package(source=technology, signed=False)
    with pytest.raises(ModSignatureError):
        manager.validate_mod_package(unsigned)
    rewrite(technology / "config/business.json", mod_id="different-package")
    invalid, _, _ = signed_runtime_mod.build_package(source=technology)
    valid, detail, _ = manager.validate_mod_package(invalid)
    assert not valid and "contract identity" in detail
