"""runtime-inventory 静态 check + 构建 shape。"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

FHD = Path(__file__).resolve().parents[2]
SCRIPT = FHD / "scripts" / "ops" / "runtime_inventory.py"


def _load():
    spec = importlib.util.spec_from_file_location("runtime_inventory_under_test", SCRIPT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_runtime_inventory_check_passes() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "check"],
        cwd=str(FHD),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_runtime_inventory_build_shape() -> None:
    mod = _load()
    payload = mod.build_inventory(host="127.0.0.1")
    assert payload["schema"] == "xcagi.runtime_inventory/v1"
    assert "items" in payload and isinstance(payload["items"], list)
    assert payload["items"], "inventory must list topology services/processes"
    kinds = {i["kind"] for i in payload["items"]}
    assert "service" in kinds
    assert "process" in kinds


def test_runtime_inventory_projection_ignores_legacy_repository(tmp_path, monkeypatch):
    mod = _load()
    root = tmp_path / "XCagi" / "xc"
    monkeypatch.setattr(mod, "ROOT", root)
    old = tmp_path / "XCMAX"
    company = old / "成都修茈科技有限公司"
    market = company / "MODstore_deploy" / "market" / "public"
    market.mkdir(parents=True)
    filename = "download-runtime-inventory.json"
    for directory in (company, market):
        (directory / filename).write_bytes(b"archived evidence")
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(old))
    live = tmp_path / "live"
    live.mkdir()
    monkeypatch.setenv("XCMAX_PUBLIC_SITE_LIVE_ROOTS", f"{live}, {live}")
    payload = {"schema": "xcagi.runtime_inventory/v1", "ok": True}
    receipt = mod.write_projection(payload)
    local = root / "config" / "runtime_inventory.generated.json"
    published = live / filename
    assert receipt == {"ok": True, "written": [str(local), str(published)], "errors": []}
    assert json.loads(local.read_text()) == payload
    assert json.loads(published.read_text()) == payload
    for directory in (company, market):
        assert (directory / filename).read_bytes() == b"archived evidence"


def test_runtime_inventory_projection_without_legacy_checkout(tmp_path, monkeypatch):
    mod = _load()
    root = tmp_path / "XCagi" / "xc"
    monkeypatch.setattr(mod, "ROOT", root)
    legacy = tmp_path / "missing-legacy"
    live = tmp_path / "missing-live"
    monkeypatch.setenv("XCMAX_MONOREPO_ROOT", str(legacy))
    monkeypatch.setenv("XCMAX_PUBLIC_SITE_LIVE_ROOTS", str(live))
    receipt = mod.write_projection({"ok": True})
    local = root / "config" / "runtime_inventory.generated.json"
    assert receipt == {"ok": True, "written": [str(local)], "errors": []}
    assert json.loads(local.read_text()) == {"ok": True}
    assert not legacy.exists()
    assert not live.exists()
