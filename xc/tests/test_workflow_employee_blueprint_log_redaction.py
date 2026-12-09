"""Verify explicitly supplied, content-pinned employee packages without network fallback."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
from pathlib import Path

import pytest
from fastapi import FastAPI

from app.infrastructure.mods.manifest import parse_manifest
from app.infrastructure.mods.mod_manager import import_mod_backend_py
from app.infrastructure.mods.package_hashing import compute_members_hash

REPO_ROOT = Path(__file__).resolve().parents[2]
ORIGINAL_MANIFESTS = Path(__file__).parent / "fixtures/workflow_employee_manifests"
# SHA-256 of manifest.json followed by the declared backend entry at the pinned revision.
BLUEPRINTS = {
    "xcagi-workflow-employee-label-print": (
        "2b1b4f0afb52a4ee620658be5fffc8dd18e0175f3df3a99e2177cddf0229f04e",
        "61d46979589cf590612271212c520daf3340bf6915985b581a5a03057ea1f59f",
    ),
    "xcagi-workflow-employee-real-phone": (
        "a2028bd0103851b72ccfb1314695dcbff8ae3cf7780a6e4d336c8f6780ced8ee",
        "53bb33d25cdbcc17654ff5799941961c2add49400fc8efb499bc54e8bb5456d8",
    ),
    "xcagi-workflow-employee-receipt-confirm": (
        "3cb0ed5b8af7c96d09c44c1e7b374b38b9f6ec39c1a69ffa84f0f78f8831b52f",
        "8cd237d43e6f3fe6cf665a3d5e7a2e61b41012aa9320e785d0f3011558351c53",
    ),
    "xcagi-workflow-employee-shipment-mgmt": (
        "02f146c7f1d482788fb118daedd8fb6f72a376eba0f0d13cb5f57b33d201f70c",
        "a063b0bfbf7c9755040b63ef4eab98b6eefb2350805d6b27c628e6106da9743b",
    ),
}


# Release content hashes for the seven original files of each package at
# XCMAX fe71b166845b80b6b13dd9f0fb9436925790167c, using the host signature format.
SOURCE_HASHES = {
    "xcagi-workflow-employee-label-print": "dc876443e06d35c7e732ac3a7f1dca897fe0f13ad2fc410de905be5253bb97ae",
    "xcagi-workflow-employee-real-phone": "fdbacdc1297f40fb6c0af95fa4ca7e71e5f389e27a1e77b18564ff2fc102021c",
    "xcagi-workflow-employee-receipt-confirm": "08a950c96b325653fcdaec9ca0520cb6a1aa6a45cb65c7ae431eb3b94ae51fc2",
    "xcagi-workflow-employee-shipment-mgmt": "3e0885ca9de97a380f1d7f8ccb4d769050c2edc55282793e2287572230090384",
}


def _verify_package_contents(package: Path, original_manifest: bytes) -> None:
    members = []
    assert not package.is_symlink(), package
    for path in package.rglob("*"):
        relative = path.relative_to(package)
        assert not path.is_symlink(), relative
        if path.is_dir():
            continue
        if path.parent.name == "__pycache__" and path.suffix == ".pyc":
            continue
        assert path.is_file(), relative
        data = original_manifest if relative.as_posix() == "manifest.json" else path.read_bytes()
        members.append((relative.as_posix(), data))

    # Include the member count because the signature format excludes hidden metadata.
    assert len(members) == 7 and compute_members_hash(members) == SOURCE_HASHES[package.name], (
        f"Employee package differs from reviewed source: {package.name}"
    )


def _load_blueprint(mod_name: str):
    configured = os.environ.get("XCAGI_WORKFLOW_EMPLOYEE_MODS_ROOT")
    root = Path(configured).expanduser() if configured else REPO_ROOT / "xc/mods/employees"
    package = root / mod_name
    original_manifest = (ORIGINAL_MANIFESTS / f"{mod_name}.json").read_bytes()
    for relative, digest in zip(("manifest.json", "backend/blueprints.py"), BLUEPRINTS[mod_name]):
        path = package / relative
        assert path.is_file(), (
            f"Missing pinned employee contract: {path}; "
            "provide the verified package using XCAGI_WORKFLOW_EMPLOYEE_MODS_ROOT"
        )
        data = path.read_bytes()
        if relative == "manifest.json":
            assert hashlib.sha256(original_manifest).hexdigest() == digest, path
            current = original_manifest.replace(b'"version": "1.0.0"', b'"version": "1.0.1"')
            current = current.replace(b'"xcagi": ">=8.0.0"', b'"xcagi": ">=1.0.0.8"')
            # The reviewed public release changes only its version and listing flag.
            public_manifest = json.loads(current)
            public_manifest.update(version="1.0.2", public_listing=True)
            public_release = (
                json.dumps(public_manifest, ensure_ascii=False, indent=2) + "\n"
            ).encode("utf-8")
            assert data in (original_manifest, current, public_release), path
        else:
            assert hashlib.sha256(data).hexdigest() == digest, path
    _verify_package_contents(package, original_manifest)
    manifest = parse_manifest(str(package))
    assert manifest and manifest.id == mod_name and manifest.backend_entry == "blueprints"
    module = import_mod_backend_py(str(package), mod_name, manifest.backend_entry)
    assert Path(module.__file__).resolve() == (package / "backend/blueprints.py").resolve()
    assert mod_name == module.MOD_ID
    return module


@pytest.mark.parametrize("mod_name", BLUEPRINTS)
def test_workflow_employee_failure_does_not_log_or_return_exception_secret(
    mod_name: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    module = _load_blueprint(mod_name)
    secret = "customer-token-do-not-log"

    class _FailingEmployee:
        @staticmethod
        def run(_payload, _ctx):
            raise RuntimeError(secret)

    monkeypatch.setattr(module, "_load_employee_module", lambda *_args: _FailingEmployee)
    caplog.set_level(logging.INFO)

    result = asyncio.run(module._dispatch_run(mod_name, "employee", "employee", {}))

    assert result["success"] is False
    assert result["error"] == "employee run failed"
    assert secret not in caplog.text
    assert secret not in str(result)


@pytest.mark.parametrize("mod_name", BLUEPRINTS)
def test_workflow_employee_registration_log_omits_caller_mod_id(
    mod_name: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    module = _load_blueprint(mod_name)
    caller_mod_id = "tenant-secret-mod-id"
    caplog.set_level(logging.INFO)

    module.register_fastapi_routes(FastAPI(), caller_mod_id)

    assert "workflow employee mod registered" in caplog.text
    assert caller_mod_id not in caplog.text


def test_employee_contract_missing_local_package_fails_closed(tmp_path, monkeypatch):
    monkeypatch.delenv("XCAGI_WORKFLOW_EMPLOYEE_MODS_ROOT", raising=False)
    monkeypatch.setitem(_load_blueprint.__globals__, "REPO_ROOT", tmp_path)
    with pytest.raises(AssertionError, match="provide the verified package"):
        _load_blueprint(next(iter(BLUEPRINTS)))


def test_employee_contract_rejects_modified_source_before_import(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_WORKFLOW_EMPLOYEE_MODS_ROOT", str(tmp_path))
    mod_name = next(iter(BLUEPRINTS))
    package = tmp_path / mod_name
    package.mkdir()
    manifest = package / "manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    with pytest.raises(AssertionError, match="manifest.json"):
        _load_blueprint(mod_name)


@pytest.mark.parametrize(
    "field,value",
    [("version", "1.0.3"), ("public_listing", False), ("delivery_owner_user_id", 41)],
)
def test_employee_contract_rejects_unreviewed_manifest_fields(tmp_path, monkeypatch, field, value):
    mod_name = "xcagi-workflow-employee-label-print"
    package = tmp_path / mod_name
    shutil.copytree(REPO_ROOT / "xc/mods/employees" / mod_name, package)
    monkeypatch.setenv("XCAGI_WORKFLOW_EMPLOYEE_MODS_ROOT", str(tmp_path))
    manifest_path = package / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest[field] = value
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")

    def unexpected_import(*_args, **_kwargs):
        raise AssertionError("unreviewed manifest must be rejected before import")

    monkeypatch.setitem(_load_blueprint.__globals__, "import_mod_backend_py", unexpected_import)
    with pytest.raises(AssertionError, match="manifest.json"):
        _load_blueprint(mod_name)


@pytest.mark.parametrize("change", ["edit", "remove", "add"])
def test_employee_contract_rejects_unreviewed_payload(tmp_path, monkeypatch, change):
    mod_name = "xcagi-workflow-employee-label-print"
    package = tmp_path / mod_name
    shutil.copytree(REPO_ROOT / "xc/mods/employees" / mod_name, package)
    monkeypatch.setenv("XCAGI_WORKFLOW_EMPLOYEE_MODS_ROOT", str(tmp_path))
    worker = package / "backend/employees/label_print.py"
    if change == "edit":
        worker.write_bytes(worker.read_bytes() + b"\n# changed source\n")
    elif change == "remove":
        worker.unlink()
    else:
        (package / ".unexpected").write_text("extra member", encoding="utf-8")
    with pytest.raises(AssertionError, match="differs from reviewed source"):
        _load_blueprint(mod_name)
