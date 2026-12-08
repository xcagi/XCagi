"""编制内运维 employee_pack：不参与公开市场（与 market_catalog_api 一致）。"""

from __future__ import annotations

from modstore_server.duty_roster import (
    RETIRED_DUTY_EMPLOYEE_IDS,
    is_planned_duty_employee_pack,
    is_store_employee_pack,
)


def test_is_planned_duty_employee_pack_positive() -> None:
    assert is_planned_duty_employee_pack("daily-orchestrator", "employee_pack") is True


def test_is_planned_duty_employee_pack_wrong_artifact() -> None:
    assert is_planned_duty_employee_pack("daily-orchestrator", "mod") is False


def test_retired_packages_belong_to_neither_active_roster_nor_public_market() -> None:
    assert "nginx-config-engineer" in RETIRED_DUTY_EMPLOYEE_IDS
    for pkg_id in RETIRED_DUTY_EMPLOYEE_IDS:
        assert not is_planned_duty_employee_pack(pkg_id, "employee_pack"), pkg_id
        assert not is_store_employee_pack(pkg_id, "employee_pack"), pkg_id
    assert is_store_employee_pack("store-artifact-generator", "employee_pack")


def test_is_planned_duty_employee_pack_custom_pack() -> None:
    assert is_planned_duty_employee_pack("my-custom-employee", "employee_pack") is False


def test_is_planned_duty_employee_pack_empty_id() -> None:
    assert is_planned_duty_employee_pack("", "employee_pack") is False
    assert is_planned_duty_employee_pack(None, "employee_pack") is False


def test_retired_identity_denies_new_market_actions_and_preserves_prior_purchase(
    client, auth_headers, monkeypatch, tmp_path
):
    import json
    import uuid

    import pytest
    from modstore_server import catalog_store, duty_roster, employee_runtime
    from modstore_server.auth_service import decode_access_token
    from modstore_server.build_employee_pack import (
        PackSchemaError,
        register_in_packages_json,
    )
    from modstore_server.models import CatalogItem, Purchase, User, get_session_factory

    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path / "catalog"))
    monkeypatch.setenv("MODSTORE_CATALOG_UPLOAD_TOKEN", "authorized-fixture")
    pid = f"former-{uuid.uuid4().hex[:10]}-employee"
    user_id = int(decode_access_token(auth_headers["Authorization"].split()[-1])["sub"])
    archive = tmp_path / "old.xcemp"
    archive.write_bytes(b"original release content")
    rec = {"id": pid, "version": "1.0.0", "artifact": "employee_pack", "public_listing": True}
    stored = catalog_store.append_package(rec, archive)
    with get_session_factory()() as db:
        db.get(User, user_id).is_admin = True
        item = CatalogItem(
            pkg_id=pid,
            version="1.0.0",
            name=pid,
            artifact="employee_pack",
            author_id=user_id,
            is_public=True,
            compliance_status="approved",
            stored_filename=stored["stored_filename"],
            sha256=stored["sha256"],
            price=0,
        )
        db.add(item)
        db.flush()
        item_id = item.id
        purchase = Purchase(user_id=user_id, catalog_id=item_id, amount=0)
        db.add(purchase)
        db.commit()
        purchase_id = purchase.id
        assert (
            employee_runtime.load_employee_pack_resolved(db, pid, user_id=user_id)[
                "pack_id"
            ]
            == pid
        )
    assert (
        client.get(f"/v1/packages/{pid}/1.0.0/download").content == archive.read_bytes()
    )
    assert client.get(f"/api/market/catalog/{item_id}").status_code == 200
    monkeypatch.setattr(duty_roster, "RETIRED_DUTY_EMPLOYEE_IDS", [pid])
    for spelling in (pid, pid.upper()):
        assert not duty_roster.is_store_employee_pack(spelling, "employee_pack")
        assert not is_planned_duty_employee_pack(spelling, "employee_pack")
        assert duty_roster.is_restricted_market_package(spelling, "mod")
    assert duty_roster.is_store_employee_pack("independent-employee", "employee_pack")
    assert client.get("/api/market/catalog", params={"q": pid}).json()["total"] == 0
    assert all(
        row["id"] != pid for row in client.get("/v1/index.json").json()["packages"]
    )
    assert client.get(f"/v1/packages/{pid}/1.0.0/download").status_code == 404
    assert client.get(f"/api/market/catalog/{item_id}").status_code == 404
    assert (
        client.post(
            f"/api/market/catalog/{item_id}/buy", headers=auth_headers
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/market/catalog/{item_id}/download", headers=auth_headers
        ).status_code
        == 404
    )
    for action in ("approve", "restore"):
        assert (
            client.post(
                f"/api/admin/catalog/{item_id}/review",
                headers=auth_headers,
                json={"action": action},
            ).status_code
            == 403
        )
    assert (
        client.patch(
            f"/api/admin/catalog/{item_id}",
            headers=auth_headers,
            json={"is_public": True},
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/admin/catalog",
            headers=auth_headers,
            data={"pkg_id": pid, "version": "2", "name": pid},
        ).status_code
        == 403
    )
    for listing in (False, True):
        response = client.post(
            "/v1/packages",
            headers={"Authorization": "Bearer authorized-fixture"},
            data={
                "metadata": json.dumps(dict(rec, version="2", public_listing=listing))
            },
            files={"file": ("old.xcemp", archive.read_bytes(), "application/zip")},
        )
        assert response.status_code == 403
    with pytest.raises(ValueError, match="退役"):
        catalog_store.append_package(dict(rec, version="2"), archive)
    with pytest.raises(ValueError, match="退役"):
        catalog_store.promote_draft_to_stable(pid, "draft-1")
    with pytest.raises(PackSchemaError, match="退役"):
        register_in_packages_json(
            {
                "name": pid,
                "version": "2",
                "department": "engineering",
                "prompt_template": "x",
                "skills": [],
                "tools": [],
                "acceptance_criteria": [],
            },
            files_dir=tmp_path,
        )
    assert pid not in catalog_store.employee_pack_records_from_store()
    with get_session_factory()() as db:
        assert not employee_runtime.user_may_access_employee_pack(
            db, user_id, pid, execute=True
        )
        for requested in (pid, pid.upper(), pid.removesuffix("-employee")):
            with pytest.raises(ValueError):
                employee_runtime.load_employee_pack_resolved(
                    db, requested, user_id=user_id, execute=True
                )
        assert db.get(Purchase, purchase_id).catalog_id == item_id
        assert db.get(CatalogItem, item_id).pkg_id == pid
    assert catalog_store.get_package(pid, "1.0.0") == stored
    assert (catalog_store.files_dir() / stored["stored_filename"]).read_bytes() == archive.read_bytes()
