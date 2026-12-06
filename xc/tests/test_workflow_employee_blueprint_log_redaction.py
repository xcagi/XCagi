"""Run the four split employee contracts from the XCMAX revision pinned by engineering CI."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import tempfile
from pathlib import Path
from urllib.parse import quote
from urllib.request import urlopen

import pytest
from fastapi import FastAPI

from app.infrastructure.mods.manifest import parse_manifest
from app.infrastructure.mods.mod_manager import import_mod_backend_py

REPO_ROOT = Path(__file__).resolve().parents[2]
XCMAX_COMMIT = "fe71b166845b80b6b13dd9f0fb9436925790167c"
MODS_PATH = Path("成都修茈科技有限公司/FHD/mods")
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


def _cache_source(target: Path, source_path: Path, digest: str) -> None:
    if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == digest:
        return
    base = f"https://raw.githubusercontent.com/xcagi/XCMAX/{XCMAX_COMMIT}"
    url = f"{base}/{quote(source_path.as_posix())}"
    with urlopen(url, timeout=30) as response:
        data = response.read()
    assert hashlib.sha256(data).hexdigest() == digest, f"unexpected source bytes for {source_path}"
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as staging:
        staged = Path(staging) / "source"
        staged.write_bytes(data)
        staged.replace(target)


def _load_blueprint(mod_name: str, pytestconfig: pytest.Config):
    checkout = REPO_ROOT / "sibling-xcmax" / MODS_PATH
    configured = os.environ.get("XCAGI_WORKFLOW_EMPLOYEE_MODS_ROOT")
    local = Path(configured) if configured else checkout
    cached = not configured and not local.is_dir()
    root = local
    if cached:
        root = pytestconfig.cache.mkdir("workflow_employee_sources") / XCMAX_COMMIT
    package = root / mod_name
    for relative, digest in zip(("manifest.json", "backend/blueprints.py"), BLUEPRINTS[mod_name]):
        path = package / relative
        if cached:
            _cache_source(path, MODS_PATH / mod_name / relative, digest)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == digest, path
    manifest = parse_manifest(str(package))
    assert manifest and manifest.id == mod_name and manifest.backend_entry == "blueprints"
    module = import_mod_backend_py(str(package), mod_name, manifest.backend_entry)
    assert Path(module.__file__).resolve() == (package / "backend/blueprints.py").resolve()
    assert module.MOD_ID == mod_name
    return module


@pytest.mark.parametrize("mod_name", BLUEPRINTS)
def test_workflow_employee_failure_does_not_log_or_return_exception_secret(
    mod_name: str,
    pytestconfig: pytest.Config,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    module = _load_blueprint(mod_name, pytestconfig)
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
    pytestconfig: pytest.Config,
    caplog: pytest.LogCaptureFixture,
) -> None:
    module = _load_blueprint(mod_name, pytestconfig)
    caller_mod_id = "tenant-secret-mod-id"
    caplog.set_level(logging.INFO)

    module.register_fastapi_routes(FastAPI(), caller_mod_id)

    assert "workflow employee mod registered" in caplog.text
    assert caller_mod_id not in caplog.text
