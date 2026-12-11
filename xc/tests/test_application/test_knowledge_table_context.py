"""PDF 表格上下文：命中表格块时附带完整 Markdown 表格，且不跨文档。"""

from __future__ import annotations

from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag.retrieval import _attach_document_contexts, _table_context
from app.application.dataset_rag_app_service import DatasetRagApplicationService

_TABLE = "[table 1]\n| 型号 | 价格 |\n|---|---|\n| A1 | 100 元 |\n| B2 | 200 元 |"


def _ctx() -> DatasetAccessContext:
    return DatasetAccessContext(
        actor_id="alice",
        tenant_id="t1",
        permissions=frozenset({"dataset.read", "dataset.write"}),
        is_admin=False,
    )


def _service(tmp_path) -> DatasetRagApplicationService:
    return DatasetRagApplicationService(
        storage_path=tmp_path / "datasets.json",
        embedder=None,
        rebuild_workers_enabled=False,
        vector_index_backend_name="none",
    )


def test_table_context_stops_at_next_marker_and_budget() -> None:
    text = f"[page 1]\n说明文字\n{_TABLE}\n[table 2]\n| 其它 | 表 |"

    block = _table_context([text])

    assert block.startswith("[table 1]")
    assert "A1 | 100" in block
    assert "table 2" not in block

    assert _table_context([text], max_chars=20).startswith("[table 1]")
    assert len(_table_context([text], max_chars=20)) <= 20


def test_table_context_joins_across_chunks() -> None:
    first = "[table 1]\n| 型号 | 价格 |"
    second = "|---|---|\n| A1 | 100 元 |"

    assert _table_context([first, second]) == f"{first}\n{second}"


def test_query_attaches_table_context(tmp_path) -> None:
    service = _service(tmp_path)
    service.ingest_document(
        dataset_id="kb",
        source="报价单.pdf",
        text=f"[page 1]\n产品报价如下。\n{_TABLE}\n",
        tenant_id="t1",
        chunk_strategy="fixed",
        chunk_size=500,
        chunk_overlap=0,
        access_context=_ctx(),
    )
    service.ingest_document(
        dataset_id="kb",
        source="说明.md",
        text="安装说明：双击安装包后按提示完成。",
        tenant_id="t1",
        access_context=_ctx(),
    )

    result = service.query(
        dataset_id="kb", query="A1 价格", top_k=5, tenant_id="t1", access_context=_ctx()
    )

    tables = [
        (row.get("metadata") or {}).get("table_context")
        for row in result["chunks"]
        if (row.get("metadata") or {}).get("table_context")
    ]
    assert tables
    assert "| A1 | 100 元 |" in tables[0]
    assert all("安装说明" not in str(text) for text in tables)


def test_sheet_and_table_offsets_are_indexed_once_per_authorized_document():
    from app.application.dataset_rag.models import _chunk_to_dict
    from app.infrastructure.rag import RetrievedChunk

    def chunk(text, pos, *, tenant="t1", version=1):
        return RetrievedChunk(
            text=text,
            score=1.0,
            source="sample",
            chunk_index=pos,
            char_start=pos,
            char_end=pos + len(text),
            metadata={"document_id": "shared", "tenant_id": tenant, "document_version": version},
        )

    hits = [chunk("ordinary text", n) for n in range(20, 70)]
    siblings = [
        chunk("# sheet:First", 0),
        chunk("# sheet:Second", 0),
        hits[1],
        hits[0],
        *hits[2:],
        chunk("[table 1]\n|a|b|", 80),
        chunk("tail", 90),
        chunk("# sheet:OtherVersion", 0, version=2),
        chunk("# sheet:OtherTenant", 0, tenant="t2"),
    ]
    rows = [_chunk_to_dict(hit, public=True) for hit in hits]
    rows.append(_chunk_to_dict(siblings[-4], public=True))

    class CountOffsetReads:
        def __init__(self, original):
            self.chunk = original
            self.text = original.text
            self.metadata = original.metadata
            self.reads = 0

        @property
        def char_start(self):
            self.reads += 1
            return self.chunk.char_start

    tracked = [CountOffsetReads(c) for c in siblings]
    _attach_document_contexts(rows, tracked)
    assert {r["metadata"]["sheet_context"] for r in rows} == {"First"}
    assert rows[-1]["metadata"]["table_context"].startswith("[table 1]")
    assert rows[0]["metadata"].get("table_context") is None
    # One sort key and one offset index entry per selected sibling, plus its markers.
    assert [c.reads for c in tracked] == [3, 3, *([2] * (len(siblings) - 4)), 0, 0]



def test_table_hit_selects_second_table_or_omits_ambiguous_context():
    from types import SimpleNamespace

    second = "[table 2]\n| 型号 | 价格 |\n|---|---|\n| Z9 | 900 元 |"

    def chunk(text, start, *, tenant="t1", version=1, document="shared"):
        return SimpleNamespace(
            text=text,
            char_start=start,
            metadata={"document_id": document, "tenant_id": tenant, "document_version": version},
        )

    def project(hit, siblings):
        row = {"text": hit.text, "char_start": hit.char_start, "metadata": dict(hit.metadata)}
        _attach_document_contexts([row], siblings)
        assert row["text"] == hit.text
        return row["metadata"].get("table_context")

    first = chunk(_TABLE, 0)
    hit = chunk(second, len(_TABLE) + 1)
    assert project(hit, [first, hit]) == second
    assert project(first, [first, hit]) == _TABLE
    page_hit = chunk("[page 2]\n" + second, len(_TABLE) + 1)
    assert project(page_hit, [first, page_hit]) == second

    ambiguous = chunk(_TABLE + "\n" + second, 0)
    assert project(ambiguous, [ambiguous]) is None
    prose = chunk("普通段落", len(_TABLE) + 1)
    assert project(prose, [first, prose]) is None
    assert project(hit, [first]) is None
    assert project(chunk(second, 0), [first]) is None

    prefix = _TABLE + "\n" + second.rsplit("\n", 1)[0]
    previous = chunk(prefix, 0)
    continuation = chunk(second.rsplit("\n", 1)[1], len(prefix) + 1)
    assert project(continuation, [previous, continuation]) == second
    partial = second.rsplit("\n", 1)[0] + "\n| Z9"
    previous = chunk(partial, 0)
    overlap = chunk("| Z9 | 900 元 |", len(partial) - 4)
    assert project(overlap, [previous, overlap]) == second
    assert project(previous, [previous, overlap]) == second
    conflict = chunk("| Q1 | 900 元 |", len(partial) - 4)
    assert project(conflict, [previous, conflict]) is None

    for other in (
        chunk(_TABLE, 0, tenant="t2"),
        chunk(_TABLE, 0, version=2),
        chunk(_TABLE, 0, document="other"),
    ):
        row = chunk("| 普通行 |", len(_TABLE) + 1)
        assert project(row, [other, row]) is None

    gap = chunk("| 无法确认归属 |", len(_TABLE) + 20)
    assert project(gap, [first, gap]) is None
    page_row = chunk("[page 2]\n| 普通行 |", len(_TABLE) + 1)
    assert project(page_row, [first, page_row]) is None


def test_query_second_table_keeps_its_own_evidence(tmp_path):
    service = _service(tmp_path)
    first = _TABLE + "\n"
    second = "[table 2]\n| 型号 | 价格 |\n|---|---|\n| Z9 | 900 元 |"
    service.ingest_document(
        dataset_id="kb",
        source="两张报价表.pdf",
        text=first + second,
        tenant_id="t1",
        chunk_strategy="fixed",
        chunk_size=len(first),
        chunk_overlap=0,
        access_context=_ctx(),
    )
    result = service.query(
        dataset_id="kb", query="Z9 900 元", top_k=5, tenant_id="t1", access_context=_ctx()
    )
    hits = [row for row in result["chunks"] if "Z9" in row["text"]]
    assert hits
    assert all(row["metadata"].get("table_context") == second for row in hits)
