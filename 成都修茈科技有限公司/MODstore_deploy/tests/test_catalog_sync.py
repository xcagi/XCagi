from pathlib import Path
from unittest.mock import MagicMock

import pytest

from modstore_server.catalog_sync import (
    _commerce_price,
    market_catalog_files_dir,
    normalize_industry,
    upsert_catalog_item_from_xc_package_dict,
)


class TestIndustryNormalization:
    def test_object_uses_id(self):
        assert normalize_industry({"id": "考勤", "name": "通用考勤能力", "units": {}}) == "考勤"

    def test_object_falls_back_to_name(self):
        assert normalize_industry({"id": "", "name": "制造"}) == "制造"

    @pytest.mark.parametrize(
        "legacy",
        [
            "{'id': '考勤', 'name': '通用考勤能力', 'units': {'primary': '天'}}",
            str({"id": "考勤", "name": "通用考勤能力", "description": "历史" * 1600}),
        ],
    )
    def test_legacy_python_object_repr_is_parsed_as_data(self, legacy):
        assert normalize_industry(legacy) == "考勤"

    def test_json_object_string_is_parsed(self):
        assert normalize_industry('{"id": "制造", "name": "离散制造"}') == "制造"

    def test_blank_defaults_to_general(self):
        assert normalize_industry("  ") == "通用"

    def test_oversized_value_is_rejected(self):
        with pytest.raises(ValueError, match="at most 64"):
            normalize_industry("行" * 65)


class TestCommercePrice:
    def test_free_mode(self):
        assert _commerce_price({"mode": "free"}) == 0.0

    def test_paid_mode(self):
        assert _commerce_price({"mode": "paid", "price": 9.99}) == 9.99

    def test_paid_mode_with_amount(self):
        assert _commerce_price({"mode": "paid", "amount": 19.99}) == 19.99

    def test_none_input(self):
        assert _commerce_price(None) == 0.0

    def test_non_dict_input(self):
        assert _commerce_price("not a dict") == 0.0

    def test_empty_dict(self):
        assert _commerce_price({}) == 0.0

    def test_invalid_price(self):
        assert _commerce_price({"mode": "paid", "price": "abc"}) == 0.0

    def test_zero_price(self):
        assert _commerce_price({"mode": "paid", "price": 0}) == 0.0


class TestUpsertCatalogItem:
    def test_skip_when_no_pkg_id(self):
        session = MagicMock()
        upsert_catalog_item_from_xc_package_dict(session, {"version": "1.0"})
        session.add.assert_not_called()

    def test_skip_when_no_version(self):
        session = MagicMock()
        upsert_catalog_item_from_xc_package_dict(session, {"id": "pkg1"})
        session.add.assert_not_called()

    def test_create_new_item(self):
        session = MagicMock()
        session.query().filter().first.return_value = None

        record = {
            "id": "test-pkg",
            "version": "1.0.0",
            "name": "Test Package",
            "description": "A test package",
            "artifact": "mod",
            "industry": "测试",
            "commerce": {"mode": "free"},
            "stored_filename": "test.zip",
            "sha256": "abc123",
        }
        upsert_catalog_item_from_xc_package_dict(session, record)
        session.add.assert_called_once()

    def test_update_existing_item(self):
        existing = MagicMock()
        session = MagicMock()
        session.query().filter().first.return_value = existing

        record = {
            "id": "existing-pkg",
            "version": "2.0.0",
            "name": "Updated Package",
            "description": "Updated description",
            "commerce": {"mode": "paid", "price": 5.0},
        }
        upsert_catalog_item_from_xc_package_dict(session, record)
        assert existing.version == "2.0.0"
        assert existing.name == "Updated Package"

    def test_name_defaults_to_pkg_id(self):
        session = MagicMock()
        session.query().filter().first.return_value = None

        record = {"id": "my-pkg", "version": "1.0"}
        upsert_catalog_item_from_xc_package_dict(session, record)
        added = session.add.call_args[0][0]
        assert added.name == "my-pkg"

    def test_with_author_id(self):
        session = MagicMock()
        session.query().filter().first.return_value = None

        record = {"id": "authored-pkg", "version": "1.0"}
        upsert_catalog_item_from_xc_package_dict(session, record, author_id=42)
        added = session.add.call_args[0][0]
        assert added.author_id == 42


class TestMarketCatalogFilesDir:
    def test_returns_path(self):
        result = market_catalog_files_dir()
        assert isinstance(result, Path)


def test_admin_backfill_preserves_market_ownership_purchases_and_history(client, monkeypatch):
    import copy
    from uuid import uuid4

    from modstore_server import catalog_sync
    from modstore_server.auth_service import create_access_token
    from modstore_server.models import CatalogItem, User, UserMod, get_session_factory

    factory = get_session_factory()
    key = uuid4().hex
    existing_id, missing_id, conflict_id = (
        f"{key}-{suffix}" for suffix in ("third", "official", "conflict")
    )
    rows = [
        {"id": existing_id, "version": "1.0.0", "name": "旧名称", "sha256": "1" * 64},
        {"id": missing_id, "version": "1.10.0", "name": "新制品", "sha256": "2" * 64},
        {"id": missing_id, "version": "1.2.0", "name": "历史制品", "sha256": "3" * 64},
        {"id": missing_id, "version": "draft-2.0.0", "name": "未发布"},
        {"id": conflict_id, "version": "1.0.0", "sha256": "4" * 64},
        {"id": conflict_id, "version": "1.0.0", "sha256": "5" * 64},
    ]
    originals = copy.deepcopy(rows)
    monkeypatch.setattr(catalog_sync, "load_store", lambda: {"packages": rows})
    with factory() as session:
        admin = User(username=f"admin-{key}", password_hash="fixture", is_admin=True)
        creator = User(username=f"creator-{key}", password_hash="fixture")
        buyer = User(username=f"buyer-{key}", password_hash="fixture")
        session.add_all([admin, creator, buyer])
        session.flush()
        session.add_all(
            [
                CatalogItem(
                    pkg_id=existing_id,
                    version="9.0.0",
                    name="第三方商品",
                    price=27,
                    author_id=creator.id,
                    sha256="9" * 64,
                    is_public=True,
                ),
                UserMod(user_id=buyer.id, mod_id=existing_id),
            ]
        )
        creator_id, buyer_id = creator.id, buyer.id
        token = create_access_token(admin.id, admin.username, is_admin=True)
        session.commit()

    path = "/api/admin/catalog/sync-from-xc-packages"
    headers = {"Authorization": f"Bearer {token}"}
    for expected in [(1, 1), (0, 2)]:
        response = client.post(path, headers=headers)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["ok"] is False
        assert (result["inserted"], result["skipped_existing"]) == expected
        assert result["errors"] == [f"{conflict_id}: 同版本存在不同商品记录"]
        with factory() as session:
            original = session.query(CatalogItem).filter_by(pkg_id=existing_id).one()
            assert (
                original.author_id,
                original.name,
                original.version,
                original.sha256,
            ) == (creator_id, "第三方商品", "9.0.0", "9" * 64)
            assert original.price == 27 and original.is_public
            assert (
                session.query(UserMod).filter_by(user_id=buyer_id, mod_id=existing_id).count() == 1
            )
            new = session.query(CatalogItem).filter_by(pkg_id=missing_id).one()
            assert (new.name, new.version, new.sha256, new.is_public) == (
                "新制品",
                "1.10.0",
                "2" * 64,
                False,
            )
            assert session.query(CatalogItem).filter_by(pkg_id=conflict_id).first() is None
        assert rows == originals


@pytest.mark.parametrize("exists", [False, True])
def test_upsert_rejects_industry_before_orm_mutation(client, exists):
    from uuid import uuid4

    from modstore_server.models import CatalogItem, get_session_factory

    pkg_id = f"industry-validation-{uuid4().hex}"
    with get_session_factory()() as session:
        original = CatalogItem(
            pkg_id=pkg_id, version="1.0.0", name="Original", industry="制造", sha256="a" * 64
        )
        if exists:
            session.add(original)
            session.commit()
        with pytest.raises(ValueError, match="at most 64"):
            upsert_catalog_item_from_xc_package_dict(
                session,
                {"id": pkg_id, "version": "2.0.0", "industry": "行" * 65},
                author_id=42,
            )
        assert not session.new
        assert not session.dirty
        if exists:
            assert (original.version, original.industry, original.sha256, original.author_id) == (
                "1.0.0",
                "制造",
                "a" * 64,
                None,
            )
        assert session.query(CatalogItem).filter_by(pkg_id=pkg_id).count() == int(exists)


def test_admin_backfill_reports_invalid_industry_without_losing_valid_rows(client, monkeypatch):
    from copy import deepcopy
    from uuid import uuid4

    from modstore_server import catalog_sync
    from modstore_server.auth_service import create_access_token
    from modstore_server.models import CatalogItem, User, get_session_factory

    key = uuid4().hex
    valid_id, invalid_id = f"{key}-a-valid", f"{key}-z-invalid"
    rows = [
        {"id": valid_id, "version": "1.0.0", "industry": {"id": "考勤", "description": "x" * 3205}},
        {"id": invalid_id, "version": "1.0.0", "industry": {"name": "行" * 65}},
    ]
    original = deepcopy(rows)
    monkeypatch.setattr(catalog_sync, "load_store", lambda: {"packages": rows})
    with get_session_factory()() as session:
        admin = User(username=f"industry-admin-{key}", password_hash="fixture", is_admin=True)
        session.add(admin)
        session.commit()
        token = create_access_token(admin.id, admin.username, is_admin=True)
    response = client.post(
        "/api/admin/catalog/sync-from-xc-packages",
        headers={"Authorization": f"Bearer {token}"},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {
        "ok": False,
        "inserted": 1,
        "skipped_existing": 0,
        "errors": [
            f"{invalid_id}: industry must be a string or object id/name of at most 64 characters"
        ],
    }
    with get_session_factory()() as session:
        valid = session.query(CatalogItem).filter_by(pkg_id=valid_id).one()
        assert valid.industry == "考勤" and not valid.is_public
        assert session.query(CatalogItem).filter_by(pkg_id=invalid_id).first() is None
    assert rows == original
