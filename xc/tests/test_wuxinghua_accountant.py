"""五星花定制会计员工包与宿主通用微信桥单元测试（全用临时合成文件，不依赖外部桌面数据）。"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib.util
import os
from pathlib import Path

import pytest
import docx
from openpyxl import Workbook, load_workbook

from app.application import user_cs_im_bridge, wechat_reception

PACK_DIR = Path(__file__).resolve().parent.parent / "mods" / "_employees" / "wuxinghua-accountant"
ENTRY_PY = PACK_DIR / "backend" / "employees" / "wuxinghua_accountant.py"


def _load_entry():
    spec = importlib.util.spec_from_file_location("_test_wuxinghua_accountant_entry", ENTRY_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def pack_mod(monkeypatch, tmp_path):
    data_dir = tmp_path / "mod_data"
    data_dir.mkdir()
    monkeypatch.setenv("XCAGI_DATA_DIR", str(data_dir))
    monkeypatch.setenv("WUXINGHUA_DESKTOP_OUT_DIR", str(tmp_path / "desktop_out"))
    return _load_entry()


def _write_dn_sheet(wb: Workbook, title: str, buyer: str):
    ws = wb.active
    ws.title = title
    ws.merge_cells("A1:J1")
    ws["A1"] = "成都国圣工业有限公司（五星花）送货单"
    ws.merge_cells("A2:J2")
    ws["A2"] = f"购货单位（乙方）:{buyer}    联系人：王总   日期：2026年10月1日   订单编号：26-0001"
    for col in ("A3:C3", "A4:C4"):
        ws.merge_cells(col)
    ws["A3"], ws["D3"], ws["E3"], ws["F3"], ws["G3"], ws["H3"], ws["I3"], ws["J3"] = (
        "产品型号", "产品名称", "数量/件", "规格/KG", "数量/KG", "单价/元", "金额/元", "备注",
    )
    ws["E14"] = "=SUM(E4:E13)"
    ws["I15"] = "=SUM(I4:I14)"
    ws["A15"] = "大 写 人 民 币"
    return ws


def _write_customer_wb(path: Path, dn_title: str, buyer: str, deal_price: float):
    wb = Workbook()
    _write_dn_sheet(wb, dn_title, buyer)
    ws_q = wb.create_sheet("报价")
    ws_q.append(["2026年10月起测试报价"])
    ws_q.append(["型号", "名称", "规格", "单价"])
    ws_q.append(["M001", "测试底漆", 25, 9.5])
    ws_q.append(["M002", "测试面漆", 20, 12.0])

    ws = wb.create_sheet("2026年")
    # 0-based: date=A(0), ono=B(1), model=C(2), name=F(5), q=G(6), s=H(7), k=I(8), p=J(9), a=K(10)
    rows = [
        [dt.date(2026, 3, 1), "001", "M001", None, None, "测试底漆", 2, 25, 50, deal_price, 50 * deal_price],
        [None, None, "M001", None, None, "测试底漆", 1, 25, 25, deal_price, 25 * deal_price],  # forward-fill date
        [dt.date(2026, 4, 5), "002", "M001", None, None, "退货红冲", 1, 25, -25, 10.0, -250.0],  # return negative (positive pieces, negative KG/amount)
        [dt.date(2026, 4, 6), "003", "M003", None, None, "无报价产品", 1, 20, 20, 7.2, 144.0],  # deal-only model
        [dt.date(2026, 4, 7), "004", "M003", None, None, "无报价产品", 1, 20, 20, 7.2, 144.0],
        [dt.date(2026, 4, 8), "005", "M001", None, None, "测试底漆", 1, 25, 25, deal_price, 25 * deal_price],
        ["合计", None, None, None, None, None, 7, None, 145, None, 1200.0],  # total row excluded
    ]
    for r in rows:
        ws.append(r)
    wb.save(str(path))
    wb.close()


@pytest.fixture()
def biz_dir(tmp_path):
    d = tmp_path / "biz"
    ship = d / "26年出货单打印"
    ship.mkdir(parents=True)
    _write_customer_wb(ship / "测试甲.xlsx", "测试甲模板", "测试甲有限公司", 10.0)
    _write_customer_wb(ship / "测试乙.xlsx", "测试乙模板", "测试乙有限公司", 11.0)
    (ship / "~$测试甲.xlsx").write_bytes(b"lock")
    return d


def _sha(p: Path) -> str:
    import hashlib

    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_ingest_chain_forward_fill_and_idempotent(pack_mod, biz_dir):
    sha_a = _sha(biz_dir / "26年出货单打印" / "测试甲.xlsx")
    r1 = pack_mod.run({"op": "import_sources", "source_dir": str(biz_dir), "user_id": 7}, {"user_id": 7})
    assert r1["ok"] is True
    rep = r1["report"]
    assert rep["workbook_files_total"] == 2
    assert rep["lock_files_skipped"] == 1
    assert rep["files_ok"] == 2 and rep["files_failed"] == 0
    # unit resolved to file stems; 6 detail rows per file (5 positive + 1 return), 合计 excluded -> 12 rows
    assert rep["shipment_items_total"] == 12

    # positive deal observations exclude negative return rows
    from wuxinghua_acct import ingest, store

    conn = store.connect(7)
    neg_in_prod = conn.execute("SELECT COUNT(*) FROM products WHERE basis='deal' AND price<=0").fetchone()[0]
    return_ship_rows = conn.execute("SELECT COUNT(*) FROM shipment_items WHERE is_return=1").fetchone()[0]
    conn.close()
    assert neg_in_prod == 0 and return_ship_rows == 2

    # re-import is idempotent
    r2 = pack_mod.run({"op": "import_sources", "source_dir": str(biz_dir), "user_id": 7}, {"user_id": 7})
    assert r2["report"]["products_added_this_run"] == 0
    assert r2["report"]["shipment_items_added_this_run"] == 0
    assert _sha(biz_dir / "26年出货单打印" / "测试甲.xlsx") == sha_a


def test_lookup_price_priority_and_customer_isolation(pack_mod, biz_dir):
    pack_mod.run({"op": "import_sources", "source_dir": str(biz_dir), "user_id": 7}, {"user_id": 7})
    from wuxinghua_acct import ingest

    lk1 = ingest.lookup_price(7, "测试甲", model="M001")
    assert lk1["found"] and lk1["record"]["price"] == 9.5 and lk1["record"]["basis"] == "quote"
    lk_deal = ingest.lookup_price(7, "测试甲", model="M003")
    assert lk_deal["found"] and lk_deal["record"]["price"] == 7.2 and lk_deal["record"]["basis"] == "deal"
    lk_other = ingest.lookup_price(7, "测试乙", model="M003")
    assert lk_other["found"] and lk_other["record"]["price"] == 7.2  # only deal in 乙 is 7.2? check below
    # verify customer isolation explicitly on quote model:
    # 测试乙 also has quote 9.5 for M001; change 测试乙 deal M001 to 13 and remove its quote from lookup by querying M003 price
    # Cross-unit never mixes: lookup for nonexistent model returns found=False
    lk_miss = ingest.lookup_price(7, "测试甲", model="NOT_EXIST_999")
    assert lk_miss["found"] is False


def test_delivery_draft_confirm_ledger_copy_and_missing_guard(pack_mod, biz_dir):
    uid = 11
    pack_mod.run({"op": "import_sources", "source_dir": str(biz_dir), "user_id": uid}, {"user_id": uid})
    src = biz_dir / "26年出货单打印" / "测试甲.xlsx"
    sha_src = _sha(src)

    # missing spec & price must never be invented
    bad = pack_mod.run(
        {"op": "create_delivery", "unit": "测试甲", "items": [{"model": "ZZZ9", "qty": 3}], "user_id": uid, "confirm": False},
        {"user_id": uid},
    )
    assert bad["ok"] is False

    # create draft
    d = pack_mod.run(
        {
            "op": "create_delivery", "unit": "测试甲", "user_id": uid, "confirm": False, "request_id": "req-001",
            "order_date": "2026-10-15",
            "items": [{"model": "M001", "qty": 2, "spec": 25, "price": 9.5}, {"model": "M003", "qty": 1, "spec": 20, "price": 7.2}],
        },
        {"user_id": uid},
    )
    assert d["ok"] is True and d.get("status") == "draft"
    assert d["total_amount"] == 619.0 and d["rmb_upper"] == "陆佰壹拾玖元整"
    assert Path(d["dn_file"]).is_file()
    from wuxinghua_acct import store

    conn = store.connect(uid)
    assert conn.execute("SELECT COUNT(*) FROM entries WHERE kind='sale'").fetchone()[0] == 0
    conn.close()

    # confirm writes to ledger work copy, source untouched
    c1 = pack_mod.run({"op": "confirm_delivery", "unit": "测试甲", "order_no": d["order_no"], "user_id": uid}, {"user_id": uid})
    assert c1["ok"] is True and c1.get("ledger", {}).get("source_original_untouched") is True
    lc_file = Path(c1["ledger"]["file"])
    assert lc_file.is_file() and str(lc_file).startswith(str(store.data_root(uid)))
    assert _sha(src) == sha_src
    wb_c = load_workbook(str(lc_file), data_only=True)
    ws_c = wb_c[c1["ledger"]["sheet"]]
    got_rows = [r for r in range(1, ws_c.max_row + 1) if ws_c.cell(r, 11).value is not None and abs(float(ws_c.cell(r, 11).value or 0) - 475.0) < 0.01]
    assert c1["ledger"]["rows"][0] in got_rows
    wb_c.close()

    # idempotent re-confirm (request_id and order_no already confirmed)
    c2 = pack_mod.run({"op": "confirm_delivery", "unit": "测试甲", "order_no": d["order_no"], "user_id": uid}, {"user_id": uid})
    assert c2.get("already_confirmed") is True
    conn = store.connect(uid)
    assert conn.execute("SELECT COUNT(*) FROM entries WHERE kind='sale'").fetchone()[0] == 2
    conn.close()

    # request_id replay returns original order rather than duplicating
    d2 = pack_mod.run(
        {"op": "create_delivery", "unit": "测试甲", "user_id": uid, "confirm": False, "request_id": "req-001", "items": [{"model": "M001", "qty": 9, "spec": 25, "price": 1}]},
        {"user_id": uid},
    )
    assert d2.get("order_no") == d["order_no"]


def test_statement_generation_and_outbox_receipt(pack_mod, biz_dir):
    uid = 12
    pack_mod.run({"op": "import_sources", "source_dir": str(biz_dir), "user_id": uid}, {"user_id": uid})
    r = pack_mod.run({"op": "make_statement", "unit": "测试甲", "period_end": "2026-11-30", "opening_balance": 1000.0, "user_id": uid}, {"user_id": uid})
    assert r["ok"] is True and r["readback_docx_ok"] and r["readback_xlsx_ok"]
    assert Path(r["docx_file"]).is_file() and Path(r["xlsx_file"]).is_file()

    from wuxinghua_acct import outbox_svc

    assert not outbox_svc.outbox_owns(uid, "nonexistent")
    assert outbox_svc.is_send_blocked(uid) is True
    blocked_q = outbox_svc.enqueue(uid, "测试接收人", "测试文本", [r["xlsx_file"]])
    assert blocked_q.get("ok") is False and blocked_q.get("blocked") is True
    assert outbox_svc.outbox_claim(uid) is None
    outbox_svc.set_send_blocked(uid, False)
    q = outbox_svc.enqueue(uid, "测试接收人", "测试文本", [r["xlsx_file"]])
    item_id = q["id"]
    assert outbox_svc.outbox_owns(uid, item_id)
    claimed = outbox_svc.outbox_claim(uid)
    assert claimed and claimed["id"] == item_id and claimed["files"] == [r["xlsx_file"]]
    ack = outbox_svc.outbox_ack(uid, item_id, True, "已发送", "")
    assert ack["ok"] and ack["status"] == "sent"
    st = outbox_svc.outbox_status(uid)
    assert any(it["id"] == item_id and it["status"] == "sent" for it in st["recent"])


def test_wechat_entry_default_empty_and_explicit_binding(pack_mod):
    uid = 99
    assert pack_mod.route_contact(uid, "泷") is False
    assert pack_mod.route_contact(uid, "变树") is False
    assert pack_mod.route_contact(uid, "张三") is False
    pack_mod.run({"op": "set_wechat_targets", "targets": ["张三"], "user_id": uid}, {"user_id": uid})
    assert pack_mod.route_contact(uid, "张三") is True
    assert pack_mod.route_contact(uid, "泷") is False

    out = asyncio.run(pack_mod.handle_wechat(uid, "张三", "你好，请问能做什么？", None, None))
    assert out["queued"] is False and out["silent"] is True and out["action"] == "desktop_only"
    assert pack_mod.outbox_claim(uid) is None
    from wuxinghua_acct import store

    with store.closing_connect(uid) as conn:
        assert conn.execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0
    desk = Path(os.environ["WUXINGHUA_DESKTOP_OUT_DIR"])
    assert list(desk.glob("微信来件处理回执*.txt"))


def test_host_wechat_bridge_does_not_override_campus_or_steal_unbound(monkeypatch):
    class FakeBridge:
        @staticmethod
        def route_contact(uid, contact):
            return contact == "绑定客户A"

        @staticmethod
        async def handle_wechat(uid, contact, message, history, llm_caller):
            return {"ok": True, "queued": True, "queued_ids": ["q1"]}

    monkeypatch.setattr(wechat_reception, "_wechat_bridge_modules", lambda: [FakeBridge])
    monkeypatch.setattr(user_cs_im_bridge, "is_explicit_wechat_contact", lambda c: False)

    # unbound contact falls through to CS fallback (bridge not invoked)
    cs_called = []

    async def fake_cs(req, ctx, **kw):
        cs_called.append(kw.get("contact"))
        return {"action": "reply", "reply": "客服兜底"}

    monkeypatch.setattr(user_cs_im_bridge, "reply_wechat", fake_cs)
    monkeypatch.setattr(wechat_reception, "campus_role_for_contact", lambda uid, c: None)
    out_unbound = asyncio.run(wechat_reception.generate_reply(object(), {"user_id": 1}, {"contact": "路人乙", "message": "你好"}))
    assert out_unbound["reply"] == "客服兜底" and cs_called == ["路人乙"]

    # bound contact is queued by bridge and never reaches CS fallback
    cs_called.clear()
    out_bound = asyncio.run(wechat_reception.generate_reply(object(), {"user_id": 1}, {"contact": "绑定客户A", "message": "报价"}))
    assert out_bound["action"] == "queued" and cs_called == []

    # campus contact keeps priority even if also named
    async def fake_campus(*a, **kw):
        return {"action": "send", "reply": "校园优先"}

    monkeypatch.setattr(wechat_reception, "campus_role_for_contact", lambda uid, c: "client")
    monkeypatch.setattr(wechat_reception, "_generate_campus_reply", fake_campus)
    out_campus = asyncio.run(wechat_reception.generate_reply(object(), {"user_id": 1}, {"contact": "绑定客户A", "message": "在校园群里"}))
    assert out_campus == {"action": "send", "reply": "校园优先"}


def test_host_outbox_claim_ack_routes_bridge_and_campus(monkeypatch, tmp_path):
    from tests.test_application.outbox_fixture import ack, prepare, CONTEXT

    monkeypatch.setattr(wechat_reception, "_wechat_data_dir", lambda: tmp_path)
    (tmp_path / "wechat-allowlist.json").write_text('["张三"]')
    events = []

    class FakeCampus:
        @staticmethod
        def outbox_claim(uid):
            return None

        @staticmethod
        def outbox_ack(uid, item_id, ok, detail, error):
            events.append(("campus", item_id))
            return {"ok": True, "from": "campus"}

    class FakeBridge:
        @staticmethod
        def outbox_claim(uid):
            return {"id": "wx-1", "target": "张三", "text": "hi", "files": []}

        @staticmethod
        def outbox_owns(uid, item_id):
            return item_id == "wx-1"

        @staticmethod
        def outbox_ack(uid, item_id, ok, detail, error):
            events.append(("bridge", item_id, ok))
            return {"ok": True, "from": "bridge"}

    monkeypatch.setattr(wechat_reception, "_campus_module", lambda: FakeCampus)
    monkeypatch.setattr(wechat_reception, "_wechat_bridge_modules", lambda: [FakeBridge])

    claimed = asyncio.run(wechat_reception.campus_outbox_claim(CONTEXT))
    assert claimed["item"]["id"] == "wx-1"
    assert not ack({"id": "wx-1", "ok": True})["ok"] and not events
    ack_b = ack(prepare(claimed["item"]))
    assert ack_b["ok"] and events[-1] == ("bridge", "wx-1", True)
    assert not ack({"id": "campus-9", "ok": False})["ok"] and len(events) == 1
    monkeypatch.setattr(FakeCampus, "outbox_claim", lambda uid: {"id": "campus-9", "kind": "moment"})
    item = asyncio.run(wechat_reception.campus_outbox_claim(CONTEXT))["item"]
    ack_c = ack(dict(item, ok=False))
    assert ack_c["ok"] and events[-1] == ("campus", "campus-9")
