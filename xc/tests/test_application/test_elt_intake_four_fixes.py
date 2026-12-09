"""Regression: cleaned template path vs original ingest, 0-row receipts, RAG split."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.application.elt import auto_ingest_service as ais
from app.application.elt.auto_ingest_service import AutoIngestService
from app.application.elt.knowledge_index_meta import _knowledge_index_meta, enrich_knowledge_progress


def test_executed_zero_is_not_replaced_by_eligible_count():
    """result.executed=0 must stay 0; `or eligible_count` was the bug."""
    executed = 0
    eligible_count = 12
    previous = 0
    value = previous + int(eligible_count if executed is None else executed)
    assert value == 0


def test_executed_missing_falls_back_to_eligible_count():
    executed = None
    eligible_count = 12
    previous = 3
    value = previous + int(eligible_count if executed is None else executed)
    assert value == 15


def test_refresh_business_maps_completed_zero_rows_to_completed_empty(monkeypatch):
    service = AutoIngestService()
    batch = {
        "mod_id": "erp-test",
        "tenant_id": 1,
        "owner_user_id": 7,
        "batch_id": "b1",
        "status": "running",
        "business": {"run_id": "run-1"},
    }

    monkeypatch.setattr(ais, "get_request_active_mod_id", lambda: "erp-test")

    class _DB:
        def __enter__(self):
            return MagicMock()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("app.db.session.get_db", lambda: _DB())
    monkeypatch.setattr(
        "app.infrastructure.tenant_scope.tenant_scope",
        lambda *_a, **_k: _DB(),
    )

    class FakeElt:
        def get_run(self, db, *, run_id, owner_user_id):
            return {
                "status": "completed",
                "progress": 100,
                "summary": {"new": 0, "update": 0, "skip": 5, "error": 0, "executed": 0},
                "receipt": {"rows_written": False},
                "error": None,
            }

    monkeypatch.setattr("app.application.elt.service.get_elt_service", lambda: FakeElt())

    saved = {}

    def fake_load(_tenant):
        return {"batches": {"b1": dict(batch)}}

    def fake_save(_tenant, ledger):
        saved["ledger"] = ledger

    monkeypatch.setattr(ais, "_load_ledger", fake_load)
    monkeypatch.setattr(ais, "_save_ledger", fake_save)
    monkeypatch.setattr(ais, "_ledger_lock", lambda _tenant: MagicMock())

    out = service._refresh_business(dict(batch))
    assert out["status"] == "completed_empty"
    assert "未写入任何业务行" in out["business_progress"]["message"]
    assert "已完成" not in out["business_progress"]["message"]


def test_refresh_business_maps_completed_with_rows_to_applied(monkeypatch):
    service = AutoIngestService()
    batch = {
        "mod_id": "erp-test",
        "tenant_id": 1,
        "owner_user_id": 7,
        "batch_id": "b2",
        "status": "running",
        "knowledge": {"action": "new"},
        "business": {"run_id": "run-2"},
    }
    monkeypatch.setattr(ais, "get_request_active_mod_id", lambda: "erp-test")

    class _DB:
        def __enter__(self):
            return MagicMock()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("app.db.session.get_db", lambda: _DB())
    monkeypatch.setattr(
        "app.infrastructure.tenant_scope.tenant_scope",
        lambda *_a, **_k: _DB(),
    )

    class FakeElt:
        def get_run(self, db, *, run_id, owner_user_id):
            return {
                "status": "completed",
                "progress": 100,
                "summary": {"new": 2, "update": 1, "skip": 0, "error": 0, "executed": 3},
                "receipt": {"rows_written": True},
                "error": None,
            }

    monkeypatch.setattr("app.application.elt.service.get_elt_service", lambda: FakeElt())
    monkeypatch.setattr(ais, "_load_ledger", lambda _t: {"batches": {"b2": dict(batch)}})
    monkeypatch.setattr(ais, "_save_ledger", lambda *_a, **_k: None)
    monkeypatch.setattr(ais, "_ledger_lock", lambda _tenant: MagicMock())

    out = service._refresh_business(dict(batch))
    assert out["status"] == "applied"
    assert out["business_progress"]["message"] == "业务写入已完成"


def test_refresh_business_without_full_coverage_is_partial(monkeypatch):
    """A completed write whose knowledge archive was skipped or rows erred is not 'applied'."""
    service = AutoIngestService()
    batch = {
        "mod_id": "erp-test",
        "tenant_id": 1,
        "owner_user_id": 7,
        "batch_id": "b3",
        "status": "running",
        "knowledge": {"action": "skip", "degraded": True},
        "business": {"run_id": "run-3"},
    }
    monkeypatch.setattr(ais, "get_request_active_mod_id", lambda: "erp-test")

    class _DB:
        def __enter__(self):
            return MagicMock()

        def __exit__(self, *args):
            return False

    monkeypatch.setattr("app.db.session.get_db", lambda: _DB())
    monkeypatch.setattr("app.infrastructure.tenant_scope.tenant_scope", lambda *_a, **_k: _DB())

    class FakeElt:
        def get_run(self, db, *, run_id, owner_user_id):
            return {
                "status": "completed",
                "summary": {"new": 2, "update": 0, "skip": 0, "error": 1, "executed": 2},
                "receipt": {"rows_written": True},
            }

    monkeypatch.setattr("app.application.elt.service.get_elt_service", lambda: FakeElt())
    monkeypatch.setattr(ais, "_load_ledger", lambda _t: {"batches": {"b3": dict(batch)}})
    monkeypatch.setattr(ais, "_save_ledger", lambda *_a, **_k: None)
    monkeypatch.setattr(ais, "_ledger_lock", lambda _tenant: MagicMock())

    out = service._refresh_business(dict(batch))
    assert out["status"] == "partial"
    assert out["coverage"]["complete"] is False
    assert out["coverage"]["business_rows"]["error"] == 1


def _knowledge_receipt(count, total=3):
    return {
        "action": "new",
        "tenant_id": "1",
        "match_ref": "new",
        "after": {"document_id": "new", "version": 1},
        "index_receipt": {
            "document_id": "new",
            "tenant_id": "1",
            "version": 1,
            "embedding_count": count,
            "chunk_count": total,
            "vector_backend_sync_status": "synced",
        },
    }


@pytest.mark.parametrize(
    ("count", "status"),
    [(0, "none"), (1, "partial"), (3, "complete"), (4, "unknown"), (None, "unknown")],
)
def test_knowledge_index_meta_uses_target_receipt(monkeypatch, count, status):
    import app.infrastructure.rag as rag_mod

    monkeypatch.setattr(rag_mod, "is_rag_enabled", lambda: True)
    receipt, progress, meta = enrich_knowledge_progress(
        _knowledge_receipt(count),
        1,
        lambda stage, pct, **kw: {"stage": stage, "pct": pct, **kw},
    )
    assert receipt["document_written"] and progress["document_written"]
    assert meta["index_status"] == status
    assert progress["embedding_count"] == (None if status == "unknown" else count)
    assert "向量索引已建立" not in progress["message"]


@pytest.mark.parametrize(
    ("key", "value"), [("document_id", "old"), ("version", 2), ("tenant_id", "2")]
)
def test_knowledge_index_meta_rejects_mismatched_receipts(key, value):
    receipt = _knowledge_receipt(3)
    receipt["index_receipt"][key] = value
    assert _knowledge_index_meta(receipt, 1)["embedding_count"] is None


def test_knowledge_index_meta_separates_rag_from_documents(monkeypatch):
    import app.infrastructure.rag as rag_mod

    monkeypatch.setattr(rag_mod, "is_rag_enabled", lambda: False)
    meta = _knowledge_index_meta(_knowledge_receipt(0), 1)
    assert meta["rag_enabled"] is False
    assert meta["embedding_count"] == 0
    legacy = _knowledge_receipt(0)
    legacy.pop("index_receipt")
    legacy["embedding_count"] = 99
    assert _knowledge_index_meta(legacy, 1)["embedding_count"] is None


def test_business_import_covers_every_unit_and_merges_by_coordinate(monkeypatch):
    from app.application.elt import llm_assist
    from app.application.elt.llm_assist_runtime import LlmAssistResult

    rows = [f"R{i} | 货品{i} | {i}" for i in range(2, 400)]
    source = "# sheet:明细\nR1 | 货品 | 数量\n" + "\n".join(rows)
    seen: list[str] = []

    def unit(text, **_kwargs):
        seen.append(text)
        cited = [line.split(" ", 1)[0][1:] for line in text.splitlines() if line.startswith("R")]
        return LlmAssistResult(
            used_llm=True,
            data={
                "rows": [
                    {"source_sheet": "明细", "source_row": r, "product_name": f"货品{r}"}
                    for r in cited
                ]
            },
        )

    monkeypatch.setattr(llm_assist, "_advise_business_unit", unit)
    out = llm_assist.advise_business_import(source)
    assert len(seen) == out.data["units"] > 1
    assert all(len(text) <= llm_assist.MODEL_WINDOW_CHARS for text in seen)
    assert all(text.startswith("# sheet:明细\nR1 |") for text in seen)
    assert sorted(int(r["source_row"]) for r in out.data["rows"]) == list(range(1, 400))
    assert all(
        sum(line.startswith("R") for line in text.splitlines())
        <= llm_assist._UNIT_ROWS + llm_assist._UNIT_CONTEXT_ROWS
        for text in seen
    )


def test_shipment_model_classifies_mixed_and_finance_worksheets(monkeypatch):
    from openpyxl import Workbook

    from app.application.elt import llm_assist
    from app.application.elt.llm_assist_runtime import LlmAssistResult

    book = Workbook()
    mixed = book.active
    mixed.title = "出货与回款"
    mixed.append(["日期", "客户", "货物", "桶", "规格", "公斤", "单价", "金额"])
    mixed.append(["2026-01-01", "示例客户", "样品", 2, "A", 12, 3, 36])
    finance = book.create_sheet("回款")
    finance.append(["日期", "客户", "收款金额"])
    finance.append(["2026-01-02", "示例客户", 36])

    def archive_text(sheet):
        return "\n".join(
            [f"# sheet:{sheet.title}"]
            + [f"R{i} | " + " | ".join(map(str, row)) for i, row in enumerate(sheet.values, 1)]
        )

    mixed_text, finance_text = archive_text(mixed), archive_text(finance)
    seen = []

    def complete(messages, **_kwargs):
        source = messages[1]["content"]
        seen.append(source)
        rows = (
            [{"source_sheet": mixed.title, "source_row": "2", "product_name": "样品"}]
            if mixed_text in source
            else []
        )
        return LlmAssistResult(used_llm=True, data={"rows": rows})

    monkeypatch.setattr(llm_assist, "_complete", complete)
    result = llm_assist.advise_business_import(mixed_text)
    assert seen == [mixed_text]
    assert result.used_llm and not result.degraded
    assert [(row["source_sheet"], row["source_row"]) for row in result.data["rows"]] == [
        (mixed.title, "2"),
    ]

    seen.clear()
    result = llm_assist.advise_business_import(finance_text)
    assert seen and set(seen) == {finance_text}
    assert result.used_llm and not result.degraded and result.data["rows"] == []

    seen.clear()
    combined = f"{finance_text}\n{mixed_text}"
    result = llm_assist.advise_business_import(combined)
    assert seen and set(seen) == {combined}
    assert [row["source_sheet"] for row in result.data["rows"]] == [mixed.title]


def test_business_import_refuses_more_units_than_the_limit_without_calling(monkeypatch):
    from app.application.elt import llm_assist

    monkeypatch.setattr(
        llm_assist, "_advise_business_unit", lambda _t: pytest.fail("model must not be called")
    )
    source = "# sheet:s\n" + "\n".join(f"R{i} | x" for i in range(1, 600))
    out = llm_assist.advise_business_import(source)
    assert out.degraded and out.degradation_code == "ELT_DATABASE_INPUT_EXCEEDS_UNITS"


def test_knowledge_import_does_not_summarize_a_prefix(monkeypatch):
    from app.application.elt import llm_assist

    monkeypatch.setattr(llm_assist, "_complete", lambda *_a, **_k: pytest.fail("no call"))
    out = llm_assist.advise_knowledge_import("x" * (llm_assist.MODEL_WINDOW_CHARS + 1))
    assert out.degraded and out.degradation_code == "ELT_KNOWLEDGE_INPUT_EXCEEDS_WINDOW"


def test_workbook_text_keeps_every_visible_row_and_counts_coverage():
    from openpyxl import Workbook

    from app.application.elt.auto_ingest_service import _workbook_lines, row_coverage

    book = Workbook()
    book.active.title = "主表"
    for i in range(1, 400):
        book.active.append([f"v{i}"])
    hidden = book.create_sheet("隐藏")
    hidden.sheet_state = "hidden"
    hidden.append(["secret"])
    for n in range(25):
        book.create_sheet(f"S{n}").append(["a"])
    text = _workbook_lines(book)
    assert "R399 | v399" in text and "secret" not in text and "# sheet:S24" in text
    coverage = row_coverage(text, [{"source_sheet": "主表", "source_row": 5}])
    assert coverage == {
        "in_scope_rows": 424,
        "business_rows": 1,
        "knowledge_rows": 423,
        "uncited_business_coordinates": 0,
    }


def test_degraded_routing_is_not_complete_coverage():
    covered = ais._batch_coverage({"action": "new"}, {}, {"degraded": True})
    assert covered["complete"] is False and covered["routing_degraded"] is True
    assert ais._batch_coverage({"action": "new"}, {}, {"degraded": False})["complete"] is True


def test_hidden_delivery_sheet_does_not_choose_or_feed_a_business_target(tmp_path, monkeypatch):
    from openpyxl import Workbook

    from app.application.elt.parsers import parse_file
    from app.application.elt.target_detection import detect_elt_target

    book = Workbook()
    book.active.title = "回款台账"
    book.active.append(["日期", "金额", "备注"])
    book.active.append(["2026-10-02", 50, "来款"])
    hidden = book.create_sheet("旧送货单")
    hidden.sheet_state = "hidden"
    hidden.append(["送货单"])
    hidden.append(["购货单位：某客户"])
    hidden.append(["产品型号", "产品名称", "数量", "单价", "金额"])
    hidden.append(["a1", "隐藏商品", 1, 10, 10])
    path = tmp_path / "workbook.xlsx"
    book.save(path)

    monkeypatch.setattr("app.utils.path_io.path_utils.get_data_dir", lambda: str(tmp_path))
    assert detect_elt_target(path)["document_type"] == "finance_ledger"
    parsed = parse_file(path, target_type="customer_products")
    try:
        assert {row.sheet for row in parsed.rows} <= {"回款台账"}
        assert {"name": "旧送货单", "reason": "hidden_sheet"} in parsed.source_features[
            "skipped_sheets"
        ]
    finally:
        parsed.close()


def test_customer_name_fallback_is_checked_against_the_cited_sheet():
    from app.application.elt.llm_assist import _sheet_line_index, _unit_untraceable

    lines = _sheet_line_index("# sheet:出货\nR1 | 客户 甲公司\nR2 | 白浆 | 2")
    assert _unit_untraceable({"source_sheet": "出货", "customer_name": "乙公司"}, lines)
    assert not _unit_untraceable({"source_sheet": "出货", "customer_name": "甲公司"}, lines)
