"""Catalog /v1 路由冒烟（内存临时目录）。"""

import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("fastapi")


def test_catalog_index_empty(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    from modstore_server.catalog_store import save_store

    save_store({"packages": []})
    from fastapi.testclient import TestClient

    from modstore_server.app import app

    c = TestClient(app)
    r = c.get("/v1/index.json")
    assert r.status_code == 200
    assert r.json() == {"packages": []}


def test_remote_only_package_requires_available_publication_state(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    from fastapi.testclient import TestClient

    from modstore_server.app import app
    from modstore_server.catalog_store import save_store
    from modstore_server.models import CatalogItem, get_session_factory

    save_store(
        {
            "packages": [
                {
                    "id": "remote-catalog-only",
                    "version": "1.0.0",
                    "download_url": "https://example.invalid/package.xcmod",
                }
            ]
        }
    )
    with get_session_factory()() as db:
        db.add(
            CatalogItem(
                pkg_id="remote-catalog-only",
                version="1.0.0",
                name="Remote",
                is_public=True,
                compliance_status="approved",
            )
        )
        db.commit()
    client = TestClient(app)
    assert client.get("/v1/packages", params={"q": "remote-catalog-only"}).json()["total"] == 1
    assert client.get("/v1/packages/remote-catalog-only/1.0.0").status_code == 200
    assert (
        len(client.get("/v1/packages/by-id/remote-catalog-only/versions").json()["versions"]) == 1
    )
    monkeypatch.setattr(
        "modstore_server.catalog_public_index._public_pkg_ids_from_db", lambda: None
    )
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes._public_pkg_ids_from_db",
        lambda: None,
    )
    assert client.get("/v1/index.json").json()["packages"] == []
    assert client.get("/v1/packages", params={"q": "remote-catalog-only"}).json()["total"] == 0
    assert client.get("/v1/packages/remote-catalog-only/1.0.0").status_code == 404
    assert client.get("/v1/packages/by-id/remote-catalog-only/versions").json()["versions"] == []


@pytest.mark.xfail(strict=False, reason="requires chromadb extra not installed in CI")
def test_catalog_upload_with_token(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    monkeypatch.setenv("MODSTORE_CATALOG_UPLOAD_TOKEN", "secret-test")
    monkeypatch.setattr(
        "modstore_server.package_sandbox_audit.run_package_audit_async",
        AsyncMock(
            return_value={
                "ok": True,
                "dimensions": {},
                "functional_tests": [],
                "summary": {"average": 100, "pass": True},
            }
        ),
    )
    monkeypatch.setattr(
        "modstore_server.api.catalog_public_routes.insert_embedding",
        lambda *args, **kwargs: "",
    )
    from modstore_server.catalog_store import save_store

    save_store({"packages": []})

    # 最小 zip：含 manifest.json（mod）
    import io
    import zipfile

    from fastapi.testclient import TestClient

    from modstore_server.app import app

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "manifest.json",
            json.dumps(
                {
                    "id": "catalog-test-mod",
                    "name": "Test",
                    "version": "0.0.1",
                    "artifact": "mod",
                    "backend": {"entry": "blueprints", "init": "mod_init"},
                    "frontend": {"routes": "routes"},
                },
                ensure_ascii=False,
            ),
        )
        zf.writestr("backend/blueprints.py", "# stub\n")
        zf.writestr("backend/mod_init.py", "def mod_init():\n    pass\n")
        zf.writestr("frontend/routes.js", "export default []\n")
    buf.seek(0)

    c = TestClient(app)
    meta = json.dumps(
        {
            "id": "catalog-test-mod",
            "version": "0.0.1",
            "name": "Test",
            "artifact": "mod",
        },
        ensure_ascii=False,
    )
    r = c.post(
        "/v1/packages",
        headers={"Authorization": "Bearer secret-test"},
        data={"metadata": meta},
        files={"file": ("catalog-test-mod-0.0.1.xcmod", buf.getvalue(), "application/zip")},
    )
    assert r.status_code == 200, r.text
    idx = c.get("/v1/index.json").json()
    assert len(idx["packages"]) == 1
    assert idx["packages"][0]["id"] == "catalog-test-mod"


def test_remove_package_deletes_json_and_file(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    from modstore_server.catalog_store import append_package, load_store, remove_package

    stub = tmp_path / "src.zip"
    stub.write_bytes(b"PK\x03\x04fake")
    append_package(
        {
            "id": "emp-del-test",
            "version": "1.0.0",
            "name": "Del",
            "artifact": "employee_pack",
        },
        stub,
    )
    data = load_store()
    assert len(data["packages"]) == 1
    fn = data["packages"][0].get("stored_filename")
    assert fn
    assert "emp-del-test" not in str(fn)
    assert str(fn).startswith("package_")
    assert (tmp_path / "files" / str(fn)).is_file()

    n = remove_package("emp-del-test", version=None)
    assert n == 1
    assert load_store()["packages"] == []
    assert not (tmp_path / "files" / str(fn)).is_file()



def test_remove_package_preserves_shared_archive(monkeypatch, tmp_path: Path):
    from modstore_server import catalog_store

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    archive = catalog_store.files_dir() / "shared.xcemp"
    archive.write_bytes(b"unchanged")
    original = {"id": "shared", "version": "draft-1.0.0", "stored_filename": archive.name}
    catalog_store.save_store({"packages": [original]})
    stable = catalog_store.promote_draft_to_stable("shared", "draft-1.0.0")

    assert catalog_store.remove_package("shared", version="draft-1.0.0") == 1
    assert catalog_store.load_store()["packages"] == [stable]
    assert archive.read_bytes() == b"unchanged"
    assert catalog_store.remove_package("shared", version="1.0.0") == 1
    assert not archive.exists()


def test_remove_package_keeps_archive_on_catalog_write_failure(monkeypatch, tmp_path: Path):
    import pytest
    from modstore_server import catalog_store

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    archive = catalog_store.files_dir() / "original.xcemp"
    archive.write_bytes(b"original")
    catalog_store.save_store({"packages": [
        {"id": "item", "version": "1.0.0", "stored_filename": archive.name}
    ]})
    original_index = catalog_store.packages_path().read_bytes()

    def fail_save(*args, **kwargs):
        raise OSError("simulated write failure")

    monkeypatch.setattr(catalog_store, "save_store", fail_save)
    with pytest.raises(OSError, match="simulated write failure"):
        catalog_store.remove_package("item")
    assert catalog_store.packages_path().read_bytes() == original_index
    assert archive.read_bytes() == b"original"


def test_remove_package_never_unlinks_outside_catalog(monkeypatch, tmp_path: Path):
    from modstore_server import catalog_store

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    outside = tmp_path / "outside.xcemp"
    outside.write_bytes(b"preserve")
    catalog_store.files_dir()
    catalog_store.save_store({"packages": [
        {"id": "bad", "version": "1.0.0", "stored_filename": str(outside)},
        {"id": "bad", "version": "2.0.0", "stored_filename": "../../outside.xcemp"}
    ]})
    assert catalog_store.remove_package("bad") == 2
    assert outside.read_bytes() == b"preserve"


def test_remove_package_keeps_committed_result_if_cleanup_root_fails(monkeypatch, tmp_path: Path):
    from modstore_server import catalog_store

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    archive = catalog_store.files_dir() / "original.xcemp"
    archive.write_bytes(b"original")
    catalog_store.save_store({"packages": [
        {"id": "item", "version": "1.0.0", "stored_filename": archive.name}
    ]})

    def fail_files_dir():
        raise OSError("simulated cleanup failure")

    monkeypatch.setattr(catalog_store, "files_dir", fail_files_dir)
    assert catalog_store.remove_package("item") == 1
    assert catalog_store.load_store()["packages"] == []
    assert archive.read_bytes() == b"original"


def test_remove_package_corrupt_or_missing_index_is_not_rewritten(monkeypatch, tmp_path: Path):
    import pytest
    from modstore_server import catalog_store

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    path = catalog_store.packages_path()
    assert catalog_store.remove_package("missing") == 0
    assert not path.exists()
    path.write_bytes(b"{invalid")
    with pytest.raises(ValueError):
        catalog_store.remove_package("missing")
    assert path.read_bytes() == b"{invalid"


def test_append_package_uses_safe_extension_and_opaque_filename(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    from modstore_server.catalog_store import append_package

    source = tmp_path / "customer supplied.secret"
    source.write_bytes(b"package")
    saved = append_package(
        {
            "id": "../../private-customer",
            "version": "1.0.0/../../escape",
            "name": "Test",
        },
        source,
    )

    stored = str(saved["stored_filename"])
    assert stored.startswith("package_")
    assert stored.endswith(".xcmod")
    assert "private-customer" not in stored
    assert (tmp_path / "catalog" / "files" / stored).is_file()


def test_remove_package_matches_int_id_in_json(monkeypatch, tmp_path: Path):
    """packages.json 中 id 可能为数字，与 URL 中的字符串 pkg_id 应对齐。"""
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    from modstore_server.catalog_store import load_store, remove_package, save_store

    save_store(
        {
            "packages": [
                {
                    "id": 42,
                    "version": "1.0.0",
                    "name": "IntId",
                    "artifact": "employee_pack",
                }
            ]
        }
    )
    assert len(load_store()["packages"]) == 1
    n = remove_package("42", version=None)
    assert n == 1
    assert load_store()["packages"] == []


def test_customer_delivery_seed_hidden_from_public_catalog(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    from fastapi.testclient import TestClient

    from modstore_server.app import app
    from modstore_server.catalog_store import append_package

    src = tmp_path / "seed.zip"
    src.write_bytes(b"PK\x03\x04seed")
    append_package(
        {
            "id": "sunbird-delivery-seed",
            "version": "1.0.0",
            "name": "Sunbird Seed",
            "artifact": "customer_delivery_seed",
            "account_mod_id": "taiyangniao-pro",
        },
        src,
    )

    c = TestClient(app)
    idx = c.get("/v1/index.json")
    assert idx.status_code == 200
    assert idx.json() == {"packages": []}
    assert c.get("/v1/packages/sunbird-delivery-seed/1.0.0").status_code == 404
    assert c.get("/v1/packages/sunbird-delivery-seed/1.0.0/download").status_code == 404
