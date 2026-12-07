"""Public catalog pricing is tied to a live SQL listing and the exact public archive."""
import hashlib
import json
import zipfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from modstore_server.agent_butler_api import ButlerMessageDTO, CorpChatDTO, butler_corp_chat
from modstore_server.models import CatalogItem, User
from modstore_server.solution_advisor_catalog import advisor_catalog_items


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
        (tmp_path / "packages.json").write_text("invalid json", encoding="utf-8")
        assert advisor_catalog_items(db, ["库存盘点"]) is None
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


@pytest.mark.asyncio
@pytest.mark.parametrize("question", ["了解本地部署和收费", "¥999 起定制和 ¥3,000 买断分别包含哪些权益？"])
async def test_official_terms_are_answered_without_market_or_model(monkeypatch, question):
    import modstore_server.agent_butler_api as facade
    import modstore_server.solution_advisor_catalog as catalog

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM"))
    monkeypatch.setattr(catalog, "advisor_catalog_items", lambda *_: pytest.fail("unexpected market query"))
    body = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), body, db=None, authorization=None)
    content = result["content"]
    assert "3,000 元" in content and "999 元起" in content
    assert "客户、商品、订单与出货管理及 AI 入口" in content
    assert "验收方式和总报价" in content
    assert "不转为 AI 余额" in content and "/pricing.html" in content
    if "本地部署" in question:
        assert "客户自己的电脑" in content and "/download" in content


@pytest.mark.asyncio
async def test_compound_question_publishes_official_terms_and_preserves_workflow(monkeypatch):
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: ("test", "example", "", None))
    monkeypatch.setattr("modstore_server.xiaoc_cs_ssot.knowledge_block_for_query", lambda *a, **kw: "")
    monkeypatch.setattr(facade, "chat_dispatch", AsyncMock(return_value={
        "ok": True, "finish_reason": "stop", "content": (
            "### 确认输入与规则\n按订单编号比对两张表。"
            "¥999 起定制和 ¥3,000 买断的具体权益尚未在权威市场目录中得到确认。\n\n"
            "### 试跑演示\n点这个链接就能开通演示环境。\n\n### 核对结果\n请标出差异行。"
        ),
    }))
    question = "订单对账怎么做？¥999 起定制和 ¥3,000 买断的具体权益是什么？能试跑、看无剪辑演示吗？"
    body = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content=question)])
    result = await butler_corp_chat(SimpleNamespace(), body, db=None, authorization=None)
    content = result["content"]
    assert result["message"] == content
    assert "按订单编号比对两张表" in content and "请标出差异行" in content
    assert "尚未在权威市场目录" not in content and "就能开通" not in content
    assert "999 元起" in content and "3,000 元" in content and "及 AI 入口" in content
    assert "无剪辑演示的可用性待确认" in content


@pytest.mark.asyncio
async def test_market_query_failure_can_be_distinguished_from_no_matches(monkeypatch):
    import modstore_server.agent_butler_api as facade

    monkeypatch.setattr(facade, "_corp_chat_rate_allow", lambda *_: None)
    monkeypatch.setattr(facade, "_public_contact_client_key", lambda *_: "test")
    monkeypatch.setattr(facade, "_resolve_corp_credentials", lambda *_: pytest.fail("unexpected LLM"))
    db = Mock()
    db.query.side_effect = OSError("catalog unavailable")
    body = CorpChatDTO(page_id="solutions", messages=[ButlerMessageDTO(role="user", content="库存盘点员工多少钱？")])
    result = await butler_corp_chat(SimpleNamespace(), body, db=db, authorization=None)
    assert result["catalog_available"] is False and result["catalog_items"] == []
    assert "暂时无法查询" in result["content"] and "未在当前公开市场目录" not in result["content"]


def test_software_followup_and_employee_followup_keep_their_subject():
    from modstore_server.solution_advisor_catalog import asks_software_terms, market_price_clause

    assert asks_software_terms(["准备本地部署", "怎么收费？"])
    assert not asks_software_terms(["库存盘点员工", "多少钱？"])
    assert market_price_clause("软件买断多少钱？库存盘点插件多少钱？") == "库存盘点插件多少钱"
