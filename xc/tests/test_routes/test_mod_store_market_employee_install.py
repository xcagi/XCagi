"""Unit tests for market catalog host-foundation status, safe download URLs, and install routing."""

from __future__ import annotations

import asyncio
import importlib
import logging
import sys
import types
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest


def _ensure_minimal_mod_sdk() -> None:
    """Provide minimal app.mod_sdk stubs only when optional heavy deps (e.g. sqlalchemy) are absent."""
    try:
        importlib.import_module("app.mod_sdk")
        return
    except ImportError:
        pass

    def ensure(name: str, attrs: dict | None = None) -> types.ModuleType:
        if name in sys.modules:
            return sys.modules[name]
        mod = types.ModuleType(name)
        mod.__path__ = []
        for k, v in (attrs or {}).items():
            setattr(mod, k, v)
        sys.modules[name] = mod
        return mod

    ensure("app")
    ensure("app.mod_sdk")
    ensure(
        "app.mod_sdk.duty_roster",
        {
            "current_workflow_employees": lambda rows: list(rows),
            "is_retired_duty_employee_id": lambda mid: str(mid).strip() in {"retired-emp"},
        },
    )
    ensure(
        "app.mod_sdk.aux_employee_store",
        {
            "STORE_COLLECTION_WORKFLOW_EMPLOYEE": "workflow_employee",
            "is_aux_employee_pack_mod_id": lambda mid: False,
        },
    )
    ensure(
        "app.mod_sdk.host_foundation",
        {
            "HOST_FOUNDATION_EMPLOYEE_PACK_ID": "xcagi-host-foundation-employee",
            "STORE_COLLECTION_HOST_FOUNDATION": "host_foundation",
            "is_host_foundation_pack_installed": lambda: False,
            "is_infrastructure_mod_hidden_from_store": lambda mid: False,
            "is_host_foundation_employee_pack": lambda mid: mid == "xcagi-host-foundation-employee",
            "is_aux_employee_pack_mod_id": lambda mid: False,
            "install_aux_employee_pack_from_repo_seed": lambda mid, activate=True: (False, "no"),
        },
    )


_ensure_minimal_mod_sdk()

from app.fastapi_routes.mod_store.catalog import CatalogPorts, CatalogViews
from app.fastapi_routes.mod_store.commands import LocalCommands
from app.fastapi_routes.mod_store.packages import (
    PackageInstaller,
    safe_catalog_download_path,
)
from app.fastapi_routes.mod_store.updates import UpdateCoordinator
from app.shell import xcagi_mods_discover


def test_mods_dir_uses_xcagi_mods_root_and_fallback_xcagi_mods_dir(tmp_path, monkeypatch):
    root_mods = tmp_path / "userData-mods"
    dir_mods = tmp_path / "explicit-mods"
    root_mods.mkdir()
    dir_mods.mkdir()

    monkeypatch.delenv("XCAGI_MODS_ROOT", raising=False)
    monkeypatch.setenv("XCAGI_MODS_DIR", str(dir_mods))
    assert xcagi_mods_discover.mods_dir() == dir_mods.resolve()

    monkeypatch.setenv("XCAGI_MODS_ROOT", str(root_mods))
    assert xcagi_mods_discover.mods_dir() == root_mods.resolve()


def test_catalog_views_marks_host_foundation_and_employees_installed(monkeypatch):
    import app.mod_sdk.host_foundation as hf

    monkeypatch.setattr(hf, "is_host_foundation_pack_installed", lambda: True)

    async def fake_packages():
        yield {"id": "xcagi-host-foundation-employee", "name": "Host", "public_listing": True}
        yield {"id": "emp-sales", "name": "Sales", "public_listing": True}
        yield {"id": "emp-other", "name": "Other", "public_listing": True}

    ports = CatalogPorts(
        items=lambda: [],
        local_row=lambda d: d,
        local_rows=lambda: [],
        installed=lambda: {"emp-sales": {"id": "emp-sales", "version": "1.0.0"}},
        remote_row=lambda raw, installed_ids: {**raw, "is_installed": raw["id"] in installed_ids},
        remote_rows=AsyncMock(return_value=[]),
        foundation=lambda rows, ids: None,
        combined=AsyncMock(return_value=([], [])),
        filter=lambda rows, **kw: rows,
        map_page=AsyncMock(return_value=([], 0)),
        base_url=lambda: "https://catalog.example.com",
        get_json=AsyncMock(return_value={}),
        market_page=AsyncMock(return_value={"items": [], "total": 0}),
        packages=fake_packages,
    )
    views = CatalogViews(ports, logging.getLogger("test"))
    rows = asyncio.run(views.remote_rows())
    installed_map = {r["id"]: r["is_installed"] for r in rows}
    assert installed_map["xcagi-host-foundation-employee"] is True
    assert installed_map["emp-sales"] is True
    assert installed_map["emp-other"] is False

    cat_app = sys.modules.get("app.application.mod_store_catalog_app")
    if cat_app is None:
        cat_app = types.ModuleType("app.application.mod_store_catalog_app")
        cat_app.is_public_catalog_row = lambda row: True
        cat_app.market_item_to_package_row = lambda item: {
            "id": item["slug"],
            "pkg_id": item["slug"],
            "name": item["name"],
            "public_listing": True,
        }
        monkeypatch.setitem(sys.modules, "app.application.mod_store_catalog_app", cat_app)
    else:
        monkeypatch.setattr(cat_app, "is_public_catalog_row", lambda row: True)
        monkeypatch.setattr(
            cat_app,
            "market_item_to_package_row",
            lambda item: {
                "id": item["slug"],
                "pkg_id": item["slug"],
                "name": item["name"],
                "public_listing": True,
            },
        )

    mapped, total = asyncio.run(
        views.map_market_catalog_page(
            {
                "items": [
                    {"id": 1, "slug": "xcagi-host-foundation-employee", "name": "Host"},
                    {"id": 2, "slug": "emp-sales", "name": "Sales"},
                ],
                "total": 2,
            }
        )
    )
    assert total == 2
    assert {r["id"]: r["is_installed"] for r in mapped} == {
        "xcagi-host-foundation-employee": True,
        "emp-sales": True,
    }


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/api/market/catalog/42/download", "/api/market/catalog/42/download"),
        ("/packages/emp-1/1.0.0/download", "/packages/emp-1/1.0.0/download"),
        ("/v1/packages/emp-1/1.0.0/download", "/v1/packages/emp-1/1.0.0/download"),
        ("https://evil.example/api/market/catalog/42/download", ""),
        ("//evil.example/api/market/catalog/42/download", ""),
        ("/api/market/catalog/42/download?token=abc", ""),
        ("/api/market/catalog/../admin/download", ""),
        ("/packages/emp-1/1.0.0/other", ""),
        ("", ""),
    ],
)
def test_safe_catalog_download_path_validation(raw, expected):
    assert safe_catalog_download_path(raw) == expected


def test_package_installer_sanitizes_download_path_and_keeps_mandatory_signature(monkeypatch):
    called_paths: list[str] = []

    async def fake_download(path: str, dest: Path, headers=None):
        called_paths.append(path)
        Path(dest).write_bytes(b"PK\x05\x06" + b"\x00" * 18)

    install_calls: list[dict] = []

    def fake_install(path: str, *, verify_signature: bool, activate: bool):
        install_calls.append({"path": path, "verify_signature": verify_signature, "activate": activate})
        return MagicMock(success=True, message="ok", data={})

    installer = PackageInstaller(
        get_json=AsyncMock(return_value={}),
        download=fake_download,
        normalize_catalog=lambda p: p,
        normalize_upload=lambda p: p,
        artifact=lambda p: "employee_pack",
        mods=MagicMock,
        employees=lambda: MagicMock(install_from_package=lambda *a, **kw: (True, "ok")),
        foundation=AsyncMock(),
        logger=logging.getLogger("test"),
        resolve_market_item=AsyncMock(return_value={"id": 99, "version": "1.0.0"}),
    )
    monkeypatch.setattr(installer, "_install", fake_install)

    # Explicit safe download_path uses /api/market/catalog/77/download directly.
    res1 = asyncio.run(
        installer.from_catalog(
            "emp-market",
            "1.0.0",
            download_path="/api/market/catalog/77/download",
        )
    )
    assert res1.success is True
    assert called_paths == ["/api/market/catalog/77/download"]
    assert install_calls[-1]["verify_signature"] is True

    # Unsafe external download_path is rejected and falls back to resolved market item path.
    called_paths.clear()
    res2 = asyncio.run(
        installer.from_catalog(
            "emp-market",
            "1.0.0",
            download_path="https://evil.example/api/market/catalog/77/download",
        )
    )
    assert res2.success is True
    assert called_paths == ["/api/market/catalog/99/download"]
    assert install_calls[-1]["verify_signature"] is True


def test_commands_install_and_updates_apply_forward_safe_download_url(monkeypatch):
    captured: list[dict] = []

    async def fake_install(pkg_id, version, **kwargs):
        captured.append({"pkg_id": pkg_id, "version": version, **kwargs})
        return MagicMock(success=True, message="ok", data={})

    class FakeRequest:
        scope = {"type": "http"}
        headers = {"content-type": "application/json"}

        def __init__(self, body: dict):
            self._body = body

        async def json(self):
            return self._body

    async def fake_payload(req):
        return {k: str(v) for k, v in (await req.json()).items() if v is not None}

    commands = LocalCommands(
        install=fake_install,
        sync=AsyncMock(),
        mods=lambda: {},
        payload=fake_payload,
        body_value=AsyncMock(return_value=""),
        split=lambda s: ("", ""),
        text=lambda v: str(v or "").strip(),
        logger=logging.getLogger("test"),
    )

    asyncio.run(
        commands.install(
            FakeRequest(
                {
                    "pkg_id": "emp-a",
                    "version": "1.0.0",
                    "download_url": "/api/market/catalog/12/download",
                }
            )
        )
    )
    assert captured[-1]["download_path"] == "/api/market/catalog/12/download"

    # Unsafe external URL is stripped before reaching installer.
    asyncio.run(
        commands.install(
            FakeRequest(
                {
                    "pkg_id": "emp-a",
                    "version": "1.0.0",
                    "download_url": "https://evil.example/api/market/catalog/12/download",
                }
            )
        )
    )
    assert "download_path" not in captured[-1]

    # UpdateCoordinator.apply preserves download_url from discovery rows.
    captured.clear()
    monkeypatch.setitem(
        sys.modules,
        "app.infrastructure.auth.dependencies",
        types.SimpleNamespace(get_logged_in_user=lambda req: types.SimpleNamespace(id=1)),
    )
    monkeypatch.setitem(
        sys.modules,
        "app.application.tenant_workspace_prefs",
        types.SimpleNamespace(resolve_workspace_owner_id=lambda req, u: "owner-1"),
    )
    coordinator = UpdateCoordinator(
        installed=lambda: {"emp-a": {"version": "1.0.0"}},
        packages=MagicMock(),
        install=fake_install,
        payload=fake_payload,
        split=lambda s: ("", ""),
        text=lambda v: str(v or "").strip(),
    )
    coordinator.discover = AsyncMock(
        return_value=types.SimpleNamespace(
            data={
                "updates_available": [
                    {
                        "mod_id": "emp-a",
                        "new_version": "1.1.0",
                        "source": "public_catalog",
                        "package_sha256": "a" * 64,
                        "download_url": "/api/market/catalog/12/download",
                    }
                ]
            }
        )
    )
    asyncio.run(coordinator.apply(FakeRequest({"pkg_id": "emp-a", "version": "1.1.0"})))
    assert captured[-1]["download_path"] == "/api/market/catalog/12/download"
