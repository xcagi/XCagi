"""Run the Mod workflow through the ERP masters, including retries and rollback."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.application.crm_core import CrmCore, CrmError
from app.db import models as m
from app.db.db_base import Base
from app.infrastructure.tenant_scope import owned_tenant_scope

_TABLES = (
    m.PurchaseUnit,
    m.Customer,
    m.UomCategory,
    m.UomUnit,
    m.Product,
    m.SalesOrder,
    m.SalesOrderItem,
    m.CrmContact,
    m.CrmLead,
    m.CrmOpportunity,
    m.CrmFollowup,
    m.CrmQuoteVersion,
    m.TaskLifecycleRecord,
    m.TaskLifecycleIdempotency,
)


@pytest.fixture()
def database(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/crm.sqlite")

    @event.listens_for(engine, "connect")
    def constraints(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine, tables=[model.__table__ for model in _TABLES])
    yield engine
    engine.dispose()


@contextmanager
def workspace(database, tenant=11):
    with owned_tenant_scope(tenant), Session(database) as db, db.begin():
        yield CrmCore(db, tenant)


def quote(price, base=0):
    return {
        "base_version": base,
        "items": [{"product_name": "样品", "quantity": 2, "unit_price": price}],
    }


def test_lead_history_quote_versions_and_selected_erp_win(database):
    with workspace(database) as crm:
        customer = crm.create("customers", {"customer_name": "示例公司"})
        lead = crm.create(
            "leads",
            {"name": "新门店", "company": "示例公司", "contact_name": "王明", "phone": "10000"},
        )
        visit = crm.create(
            "followups",
            {
                "lead_id": lead["id"],
                "content": "首次拜访",
                "next_action": "发送报价",
                "next_at": "2025-01-01T08:00:00+08:00",
            },
        )
        assert crm.summary()["due_followups"] == 1
        result = crm.convert_lead(lead["id"], {})
        oid = result["opportunity"]["id"]
        assert (result["customer"]["id"], result["lead"]["status"]) == (customer["id"], "converted")
        assert crm.convert_lead(lead["id"], {})["contact"]["id"] == result["contact"]["id"]
        assert (
            crm.list_records("followups", customer_id=customer["id"], opportunity_id=oid)["data"][
                0
            ]["id"]
            == visit["id"]
        )
        assert (
            crm.create("followups", {"opportunity_id": oid, "content": "现场演示"})["lead_id"]
            == lead["id"]
        )
        crm.complete_followup(visit["id"])
        assert crm.summary()["due_followups"] == 0
        assert crm.advance_opportunity(oid, {"stage": "qualified"})["stage"] == "qualified"
        first = crm.quote_opportunity(oid, quote("20.00"))["quote"]
        retry = crm.quote_opportunity(oid, quote(20))["quote"]
        assert (retry["id"], retry["version"], retry["total_amount"]) == (first["id"], 1, 40)
        second = crm.quote_opportunity(oid, quote("18.50", 1))["quote"]
        assert [v["version"] for v in crm.list_quotes(oid)["data"]] == [2, 1]
        assert second["id"] != first["id"] and crm.get_quote(oid)["id"] == second["id"]
        assert crm.confirm_quote(oid, 1)["quote"]["state"] == "confirmed"
    with workspace(database) as crm:
        assert crm.confirm_quote(oid, 1)["opportunity"]["stage"] == "won"
        assert crm.get_quote(oid)["version"] == 1
        assert crm.get_quote(oid)["items"][0]["product_name"] == "样品"
        assert [v["state"] for v in crm.list_quotes(oid)["data"]] == ["cancel", "confirmed"]
        assert crm.db.query(m.PurchaseUnit).count() == crm.db.query(m.Customer).count() == 1
        assert crm.db.query(m.SalesOrder).count() == crm.db.query(m.SalesOrderItem).count() == 2
        assert crm.get_record("opportunities", oid)["amount"] == "40.00"
        assert crm.summary()["won_opportunities"] == 1


def test_scope_and_invalid_commands_leave_no_partial_mutation(database):
    with workspace(database, tenant=12) as other:
        cid = other.create("customers", {"customer_name": "另一企业"})["id"]
        other_product = m.Product(tenant_id=12, name="其他产品")
        other.db.add(other_product)
        other.db.flush()
        product_id = other_product.id
    with workspace(database) as crm:
        lead_id = crm.create("leads", {"name": "本企业"})["id"]
        assert crm.list_records("customers")["total"] == 0
        with pytest.raises(CrmError) as denied:
            crm.convert_lead(lead_id, {"customer_id": cid})
        assert denied.value.status == 404
        assert crm.get_record("leads", lead_id)["status"] == "new"
        with pytest.raises(CrmError):
            crm.create("followups", {"lead_id": lead_id, "customer_id": cid, "content": "错误关联"})
        converted = crm.convert_lead(lead_id, {})
        oid = converted["opportunity"]["id"]
        with pytest.raises(CrmError) as changed:
            crm.convert_lead(lead_id, {"opportunity_name": "不同操作"})
        assert changed.value.status == 409
        with pytest.raises(CrmError):
            crm.quote_opportunity(
                oid, {"items": [{"product_id": product_id, "quantity": 1, "unit_price": 10}]}
            )
        with pytest.raises(CrmError):
            crm.quote_opportunity(oid, quote(-3))
        assert crm.db.query(m.SalesOrder).count() == 0
        assert crm.db.query(m.Customer).count() == 0
        crm.quote_opportunity(oid, quote(10))
        with pytest.raises(CrmError):
            crm.quote_opportunity(oid, quote(20))
        with pytest.raises(CrmError):
            crm.quote_opportunity(oid, quote(20, 10))
        with pytest.raises(CrmError):
            crm.advance_opportunity(oid, {"stage": "won"})
        with pytest.raises(CrmError):
            crm.advance_opportunity(oid, {"stage": "new"})
        with pytest.raises(CrmError) as no_sales_permission:
            crm.advance_opportunity(oid, {"stage": "lost"})
        assert no_sales_permission.value.status == 403
        assert (
            crm.advance_opportunity(oid, {"stage": "lost"}, allow_quote_cancellation=True)["stage"]
            == "lost"
        )
        assert crm.get_quote(oid)["state"] == "cancel"
        with pytest.raises(CrmError):
            crm.confirm_quote(oid, 1)
    with workspace(database, tenant=12) as other:
        with pytest.raises(CrmError) as hidden:
            other.get_quote(oid)
        assert hidden.value.status == 404


def test_caller_rollback_discards_all_crm_and_erp_writes(database):
    with pytest.raises(RuntimeError, match="rollback"):
        with workspace(database) as crm:
            lead = crm.create("leads", {"name": "回滚测试", "contact_name": "销售"})
            converted = crm.convert_lead(lead["id"], {})
            crm.quote_opportunity(converted["opportunity"]["id"], quote(50))
            raise RuntimeError("rollback")
    with workspace(database) as crm:
        for model in (
            m.PurchaseUnit,
            m.Customer,
            m.CrmLead,
            m.CrmContact,
            m.CrmOpportunity,
            m.SalesOrder,
            m.SalesOrderItem,
            m.CrmQuoteVersion,
        ):
            assert crm.db.query(model).count() == 0


def test_concurrent_conversion_and_quote_replay_share_one_receipt(database):
    with workspace(database) as crm:
        lead_id = crm.create("leads", {"name": "并发线索", "contact_name": "李明"})["id"]

    def race(run):
        gate = Barrier(2)

        def worker():
            with workspace(database) as crm:
                gate.wait(timeout=5)
                return run(crm)

        with ThreadPoolExecutor(2) as pool:
            calls = [pool.submit(worker) for _ in range(2)]
            return [call.result(timeout=10) for call in calls]

    converted = race(lambda crm: crm.convert_lead(lead_id, {})["opportunity"]["id"])
    assert len(set(converted)) == 1
    ids = race(lambda crm: crm.quote_opportunity(converted[0], quote(150))["quote"]["id"])
    assert len(set(ids)) == 1
    with workspace(database) as crm:
        for model in (m.CrmContact, m.CrmOpportunity, m.CrmQuoteVersion, m.SalesOrder):
            assert crm.db.query(model).count() == 1


def test_signed_scope_and_active_customer_identity(database, monkeypatch):
    with Session(database) as db, owned_tenant_scope(12):
        with pytest.raises(CrmError) as mismatch:
            CrmCore(db, 11)
        assert mismatch.value.status == 403
        with monkeypatch.context() as patch:
            patch.setattr("app.application.crm_core.tenant_filter_installed", lambda: False)
            with pytest.raises(CrmError) as filter_off:
                CrmCore(db, 12)
            assert filter_off.value.status == 503
    with workspace(database) as crm:
        old = m.PurchaseUnit(tenant_id=11, unit_name="留存客户", is_active=False)
        crm.db.add(old)
        crm.db.flush()
        assert crm.list_records("customers")["total"] == 0
        with pytest.raises(CrmError) as inactive:
            crm.create("customers", {"customer_name": old.unit_name})
        assert inactive.value.status == 409


def test_versioned_corrections_preserve_links_and_reject_stale_edits(database):
    with workspace(database) as crm:
        lead = crm.create("leads", {"name": "旧项目", "contact_name": "张敏"})
        updated = crm.update_record(
            "leads", lead["id"], {"expected_version": lead["version"], "name": "新项目"}
        )
        assert updated["version"] == lead["version"] + 1
        with pytest.raises(CrmError) as stale:
            crm.update_record(
                "leads", lead["id"], {"expected_version": lead["version"], "company": "旧值"}
            )
        assert stale.value.status == 409
        receipt = crm.convert_lead(lead["id"], {})
        contact = receipt["contact"]
        saved = crm.update_record(
            "contacts", contact["id"], {"expected_version": contact["version"], "phone": "12345"}
        )
        assert saved["phone"] == "12345"
        opportunity = receipt["opportunity"]
        crm.update_record(
            "opportunities",
            opportunity["id"],
            {"expected_version": opportunity["version"], "amount": "19.50"},
        )
        assert crm.get_record("opportunities", opportunity["id"])["amount"] == "19.50"
        with pytest.raises(CrmError) as immutable:
            crm.update_record(
                "leads",
                lead["id"],
                {"expected_version": receipt["lead"]["version"], "name": "重复变更"},
            )
        assert immutable.value.status == 409


def test_create_receipt_binds_payload_tenant_and_transaction(database):
    key = "f454fab3-f178-4994-81e5-bab9ed15d1ea"
    payload = {"name": "重试线索", "request_id": key}
    with pytest.raises(RuntimeError), workspace(database) as crm:
        crm.create("leads", payload)
        raise RuntimeError("rollback")
    with workspace(database) as crm:
        assert crm.list_records("leads")["total"] == 0
        assert crm.db.query(m.TaskLifecycleIdempotency).count() == 0
        row = crm.create("leads", payload)
    with workspace(database) as crm:
        assert crm.create("leads", payload)["id"] == row["id"]
        with pytest.raises(CrmError) as conflict:
            crm.create("leads", {**payload, "name": "另一条"})
        assert conflict.value.status == 409
        assert crm.list_records("leads")["total"] == 1
    with workspace(database, tenant=22) as other:
        assert other.create("leads", payload)["id"] != row["id"]


def test_erp_refusal_preserves_other_versions_inside_caller_transaction(database):
    from app.application.sales_lifecycle_service import SalesLifecycleService

    with workspace(database) as crm:
        lead = crm.create("leads", {"name": "外部作废"})
        oid = crm.convert_lead(lead["id"], {})["opportunity"]["id"]
        first = crm.quote_opportunity(oid, quote(20))["quote"]
        crm.quote_opportunity(oid, quote(18, 1))
        SalesLifecycleService(crm.db, tenant_id=11).cancel(first["id"])
        with pytest.raises(CrmError) as cancelled:
            crm.confirm_quote(oid, 1)
        assert cancelled.value.status == 409
        assert [version["state"] for version in crm.list_quotes(oid)["data"]] == ["quote", "cancel"]
        assert crm.get_record("opportunities", oid)["stage"] == "proposal"
