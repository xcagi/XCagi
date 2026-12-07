"""Remove listings against an isolated SQL ledger and catalog directory."""

import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from modstore_server import catalog_store, models
from modstore_server.db import db_base as models_db
from modstore_server.auth_service import create_access_token, decode_access_token
from modstore_server.models import (
    CatalogItem,
    Entitlement,
    Purchase,
    User,
    Wallet,
    get_session_factory,
)


@pytest.fixture(autouse=True)
def isolated_market(tmp_path, monkeypatch):
    monkeypatch.setenv("MODSTORE_DB_PATH", str(tmp_path / "ledger.db"))
    engine = create_engine(f"sqlite:///{tmp_path / 'ledger.db'}")
    factory = sessionmaker(bind=engine)
    for namespace in (models_db, models):
        monkeypatch.setattr(namespace, "_engine", engine)
        monkeypatch.setattr(namespace, "_SessionFactory", factory)
    monkeypatch.setattr(models_db, "_compatibility_engine_override", engine)
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    assert get_session_factory().kw["bind"] is engine
    yield
    engine.dispose()


def account(db, name, *, admin=False):
    name = name + uuid.uuid4().hex[:10]
    user = User(
        username=name,
        email=f"{name}@test.invalid",
        password_hash="unused",
        is_admin=admin,
    )
    db.add(user)
    db.flush()
    return {
        "Authorization": "Bearer " + create_access_token(user.id, name, is_admin=admin)
    }


@pytest.mark.parametrize("operation", ["remove", "employee", "purge"])
def test_historical_buyer_keeps_verified_archive_and_ledger(
    operation, client, auth_headers, tmp_path
):
    raw = b"immutable synthetic employee package"
    source = tmp_path / "original.xcemp"
    source.write_bytes(raw)
    pid = "historical-" + uuid.uuid4().hex[:10]
    rec = catalog_store.append_package(
        {
            "id": pid,
            "name": pid,
            "version": "1",
            "artifact": "employee_pack",
            "public_listing": True,
        },
        source,
    )
    with get_session_factory()() as db:
        buyer = int(
            decode_access_token(auth_headers["Authorization"].split()[-1])["sub"]
        )
        admin = account(db, "operator", admin=True)
        stranger = account(db, "stranger")
        wallet = db.query(Wallet).filter_by(user_id=buyer).first()
        if not wallet:
            wallet = Wallet(user_id=buyer)
            db.add(wallet)
        wallet.balance = 100
        item = CatalogItem(
            pkg_id=pid,
            name=pid,
            version="1",
            artifact="employee_pack",
            price=9,
            stored_filename=rec["stored_filename"],
            sha256=rec["sha256"],
            is_public=True,
            compliance_status="approved",
        )
        db.add(item)
        db.commit()
        item_id = item.id
    endpoint = f"/api/market/catalog/{item_id}"
    assert client.post(endpoint + "/buy", headers=auth_headers).status_code == 200
    assert client.get(endpoint + "/download", headers=auth_headers).content == raw
    with get_session_factory()() as db:
        receipt = db.query(Purchase).filter_by(user_id=buyer, catalog_id=item_id).one()
        grant = Entitlement(
            user_id=buyer, catalog_id=item_id, entitlement_type="asset", is_active=True
        )
        db.add(grant)
        db.commit()
        receipt_id, grant_id = receipt.id, grant.id

    if operation == "remove":
        # The normal admin delisting path also leaves this SQL identity available privately.
        with get_session_factory()() as db:
            original = db.get(CatalogItem, item_id)
            original.is_public = False
            original.compliance_status = "delisted"
            db.commit()
        assert catalog_store.remove_package(pid) == 1
    else:
        method, route = (
            ("DELETE", f"/api/admin/employee-packs/{pid}")
            if operation == "employee"
            else ("POST", "/api/admin/employee-packs/purge-all")
        )
        assert client.request(method, route, headers=stranger).status_code == 403
        for _ in range(2):
            response = client.request(method, route, headers=admin)
            assert response.status_code == 200, response.text
    assert client.get(endpoint + "/download", headers=auth_headers).content == raw

    def store_ids(headers):
        response = client.get(
            "/api/employees/", params={"scope": "store"}, headers=headers
        )
        assert response.status_code == 200, response.text
        return {row["id"] for row in response.json()}

    assert pid not in store_ids(admin)
    assert pid not in store_ids(stranger)
    assert pid in store_ids(auth_headers)
    assert client.get(endpoint + "/download", headers=stranger).status_code == 404
    assert client.get(endpoint + "/download").status_code == 401
    assert client.post(endpoint + "/buy", headers=stranger).status_code == 404
    assert client.get(f"/v1/packages/{pid}/1/download").status_code == 404
    assert client.get("/api/market/catalog", params={"q": pid}).json()["total"] == 0
    with get_session_factory()() as db:
        historical = db.get(CatalogItem, item_id)
        assert (
            historical.pkg_id == pid
            and historical.stored_filename == rec["stored_filename"]
        )
        assert (
            db.get(Purchase, receipt_id).user_id,
            db.get(Entitlement, grant_id).catalog_id,
        ) == (buyer, item_id)
        assert db.get(Entitlement, grant_id).is_active
    assert (catalog_store.files_dir() / rec["stored_filename"]).read_bytes() == raw
    # A revoked gateway purchase cannot use the old private link. A legacy wallet
    # purchase without entitlement rows still owns its original purchase record.
    with get_session_factory()() as db:
        db.get(Entitlement, grant_id).is_active = False
        db.commit()
    assert client.get(endpoint + "/download", headers=auth_headers).status_code == 404
    with get_session_factory()() as db:
        db.delete(db.get(Entitlement, grant_id))
        db.commit()
    assert client.get(endpoint + "/download", headers=auth_headers).content == raw


def test_collects_only_private_unreferenced_bytes(client):
    old_files = {
        "sql-owner": "previous.xcemp",
        "different-owner": "shared.xcemp",
        "private-scratch": "unused.xcemp",
        "promised-release": "published.xcemp",
    }
    files = catalog_store.files_dir()
    for name in old_files.values():
        (files / name).write_bytes(name.encode())
    rows = [
        {
            "id": pid,
            "version": "1",
            "artifact": "employee_pack",
            "stored_filename": name,
        }
        for pid, name in old_files.items()
    ]
    rows[-1]["public_listing"] = True
    catalog_store.save_store({"packages": rows})
    with get_session_factory()() as db:
        db.add_all(
            [
                CatalogItem(
                    pkg_id="sql-owner",
                    name="updated",
                    version="2",
                    stored_filename="new.xcemp",
                ),
                CatalogItem(
                    pkg_id="another-product",
                    version="1",
                    name="shared owner",
                    stored_filename="shared.xcemp",
                ),
            ]
        )
        db.commit()
    for pid in old_files:
        assert catalog_store.remove_package(pid) == 1
    assert catalog_store.load_store()["packages"] == []
    for pid, name in old_files.items():
        assert (files / name).exists() == (pid != "private-scratch")


def test_unknown_sql_references_keep_bytes_on_catalog_removal(client, monkeypatch):
    from sqlalchemy.exc import OperationalError

    name = "unverified.xcemp"
    path = catalog_store.files_dir() / name
    path.write_bytes(b"private")
    catalog_store.save_store({"packages": [{"id": "unknown", "stored_filename": name}]})

    def unavailable():
        raise OperationalError("history unavailable", {}, OSError())

    monkeypatch.setattr(models, "get_session_factory", unavailable)
    assert catalog_store.remove_package("unknown") == 1
    assert path.read_bytes() == b"private"
    assert catalog_store.load_store()["packages"] == []
