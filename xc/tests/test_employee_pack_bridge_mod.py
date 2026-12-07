from __future__ import annotations

import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
MOD_DIR = REPO / "mods" / "bridge" / "xcagi-office-employee-pack-bridge"


@pytest.fixture(autouse=True)
def isolated_builtin_mods(monkeypatch):
    from app.infrastructure.mods import mod_manager as mm
    from app.infrastructure.mods.registry import ModRegistry

    monkeypatch.setattr(ModRegistry, "_instance", None)

    monkeypatch.setenv("XCAGI_MODS_ROOT", str(REPO / "mods"))
    monkeypatch.setattr(mm, "_mod_manager", None)


def test_office_catalog_file():
    data = json.loads((MOD_DIR / "config" / "office_pack_catalog.json").read_text(encoding="utf-8"))
    assert len(data.get("pack_ids") or []) == 10


def test_list_office_pack_catalog():
    from app.mod_sdk.employee_pack_compat import list_office_pack_catalog

    cat = list_office_pack_catalog()
    assert cat.get("pack_count") == 10
    assert cat["entries"][0].get("format") in ("excel", "csv", "pdf", "ppt", "word", "other")


def test_decoupling_progress_payload():
    from app.mod_sdk.decoupling_progress import build_decoupling_progress_payload

    data = build_decoupling_progress_payload(["xcagi-erp-domain-bridge"])
    assert data.get("milestones_total", 0) >= 8
    assert "bridges" in data
    assert "employee_pack" in (data.get("bridges") or {})


@pytest.mark.parametrize(
    ("registered", "disk", "source", "expected", "calls"),
    [
        ("valid", "valid", True, "registered", ["registered"]),
        ("invalid", "valid", True, "disk", ["registered", "disk"]),
        ("none", "valid", False, "disk", ["registered", "disk"]),
        ("invalid", "invalid", True, "source", ["registered", "disk", "source"]),
        ("none", "none", False, None, ["registered", "disk", "source"]),
        ("error", "valid", True, "source", ["registered", "source"]),
        ("none", "error", True, "source", ["registered", "disk", "source"]),
        ("bug", "valid", True, "bug", ["registered"]),
    ],
)
def test_office_pack_mod_directory_resolution(
    monkeypatch, tmp_path, registered, disk, source, expected, calls
):
    from types import SimpleNamespace

    from app.infrastructure.mods import mod_manager
    from app.mod_sdk import employee_pack_compat, mod_views_compat

    mod_id = employee_pack_compat.OFFICE_PACK_BRIDGE_MOD_ID
    roots = {name: tmp_path / name for name in ("registered", "disk", "source", "invalid")}
    for name, path in roots.items():
        path.mkdir()
        if name != "invalid":
            (path / "manifest.json").write_text("{}", encoding="utf-8")
    observed = []

    def get_mod(mid):
        assert mid == mod_id
        observed.append("registered")
        if registered == "error":
            raise OSError("registry unavailable")
        if registered == "bug":
            raise TypeError("unexpected registry error")
        if registered == "none":
            return None
        return SimpleNamespace(mod_path=str(roots["registered" if registered == "valid" else "invalid"]))

    def resolve_mod_directory(mid):
        assert mid == mod_id
        observed.append("disk")
        if disk == "error":
            raise OSError("disk unavailable")
        if disk == "none":
            return None
        return str(roots["disk" if disk == "valid" else "invalid"])

    def source_dir(mid):
        assert mid == mod_id
        observed.append("source")
        return roots["source"] if source else None

    monkeypatch.setattr(
        mod_manager,
        "get_mod_manager",
        lambda: SimpleNamespace(get_mod=get_mod, resolve_mod_directory=resolve_mod_directory),
    )
    monkeypatch.setattr(mod_views_compat, "mod_source_dir", source_dir)

    if expected == "bug":
        with pytest.raises(TypeError, match="unexpected registry error"):
            employee_pack_compat._resolve_mod_dir()
    else:
        assert employee_pack_compat._resolve_mod_dir() == roots.get(expected)
    assert observed == calls
