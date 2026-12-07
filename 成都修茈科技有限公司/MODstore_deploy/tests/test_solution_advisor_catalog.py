"""Public catalog pricing is tied to a live SQL listing and the exact public archive."""
import hashlib
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from modstore_server.agent_butler_api import ButlerMessageDTO, CorpChatDTO, butler_corp_chat
from modstore_server.models import CatalogItem, User
from modstore_server.solution_advisor_catalog import CatalogLookupUnavailable, advisor_catalog_items


def test_public_price_uses_current_listing_and_excludes_unavailable_packages(tmp_path, monkeypatch):
    monkeypatch.setenv("MODSTORE_CATALOG_DIR", str(tmp_path))
    engine = create_engine("sqlite://")
    User.__table__.create(engine)
    CatalogItem.__table__.create(engine)
    files = tmp_path / "files"
    files.mkdir()
    records = []
    with Session(engine) as db:
        for tag in ("ok", "private", "delisted", "pending", "missing", "internal", "hidden-manifest"):
            pid = "user-customer-service-officer" if tag == "internal" else f"inventory-{tag}"
            filename = f"{tag}.zip"
            target = files / filename
            manifest = {"id": pid, "version": "1.0.2", "name": "库存盘点", "artifact": "employee_pack"}
            if tag == "hidden-manifest":
                manifest["visibility"] = "private"
            with zipfile.ZipFile(target, "w") as archive:
                archive.writestr("manifest.json", json.dumps(manifest))
            digest = hashlib.sha256(target.read_bytes()).hexdigest()
            if tag == "missing":
                target.unlink()
            records.append({"id": pid, "version": "1.0.2", "stored_filename": filename, "sha256": digest,
                            "commerce": {"price": 999}, "visibility": "private" if tag == "private" else "public"})
            db.add(CatalogItem(pkg_id=pid, name="库存盘点", version="1.0.2", artifact="employee_pack",
                               price=19.90, stored_filename=filename, sha256=digest,
                               compliance_status="pending" if tag=="pending" else "approved",
                               is_public=tag != "delisted"))
        db.commit()
        (tmp_path / "packages.json").write_text(json.dumps({"packages":records}), encoding="utf-8")
        assert [r["pkg_id"] for r in advisor_catalog_items(db, ["库存盘点"])] == ["inventory-ok"]
        assert advisor_catalog_items(db, ["库存盘点", "多少钱"])[0]["price_cny"] == "19.90"
        item = db.query(CatalogItem).filter_by(pkg_id="inventory-ok").one()
        item.price = 0
        db.commit()
        assert advisor_catalog_items(db, ["inventory-ok"])[0]["price_cny"] == "0.00"
        assert advisor_catalog_items(db, ["海龟繁育"]) == []
    engine.dispose()


@pytest.mark.asyncio
async def test_price_request_on_advisor_surface_uses_public_quote_without_model(monkeypatch):
    import modstore_server.agent_butler_api as facade
    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda key: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda request: "test")
    credentials = Mock(side_effect=AssertionError("a public price requires no model"))
    monkeypatch.setattr(facade, "_resolve_corp_credentials", credentials)
    body = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content="报价多少钱？")])
    result = await butler_corp_chat(SimpleNamespace(), body, db=None, authorization=None)
    assert result["catalog_items"] == [] and "待确认" in result["content"]
    credentials.assert_not_called()


def test_catalog_failure_is_not_empty_result():
    broken = Mock()
    broken.query.side_effect = RuntimeError("storage unavailable")
    with pytest.raises(CatalogLookupUnavailable):
        advisor_catalog_items(broken, ["库存盘点"])
