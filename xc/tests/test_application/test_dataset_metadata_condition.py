from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.application.dataset_rag.models import DatasetAccessContext
from app.domain.dataset_rag.metadata_condition import CONDITION, compile_condition
from app.fastapi_routes.knowledge.schemas import DatasetQueryRequest
from app.infrastructure.rag.dataset_vector_index import DatasetVectorSQLiteIndex
from app.infrastructure.rag.hybrid_retriever import RetrievedChunk
from tests.test_application.test_dataset_multi_query import _ctx, _service


def term(field, op, value):
    return {"field": field, "op": op, "value": value}


def policy():
    return {CONDITION: {"and": [term("amount", "gte", 100), {"or": [
        term("start", "after", "2024-02-28"), term("dept", "eq", "finance"),
    ]}]}}


@pytest.mark.parametrize("node", [
    {}, {"or": []}, {"and": "bad"}, term("x", "gt", True), term("x", "lt", "3"),
    term("x", "lt", float("nan")), term("x", "after", "2025-02-29"),
    term("x", "after", "20250201"), term("x", "unknown", 5),
    {"and": [{"or": [{"and": [{"or": [term("x", "gt", 2)]}]}]}]},
])
def test_invalid_conditions_fail_closed(node, tmp_path):
    with pytest.raises(ValidationError):
        DatasetQueryRequest(query="policy", metadata_filter={CONDITION: node})
    result = _service(tmp_path).query(dataset_id="empty", query="policy",
                                      access_context=_ctx(), metadata_filter={CONDITION: node})
    assert result["success"] is False


def test_bounds_and_types_apply_to_document_values():
    rule = compile_condition(policy())
    assert rule({"amount": 100, "start": "2024-02-29"})
    assert rule({"amount": 101.0, "start": "invalid", "dept": "finance"})
    assert not rule({"amount": "101", "dept": "finance"})
    assert not rule({"amount": True, "dept": "finance"})
    assert not rule({"amount": 100, "start": "2025-02-29"})
    assert not rule({"amount": 100, "start": "2024-02-28"})
    assert compile_condition({}) is None


@pytest.mark.parametrize("mode", ["keyword", "hybrid", "vector"])
async def test_query_and_answer_share_scoped_predicate(tmp_path, mode):
    service = _service(tmp_path)
    for name, amount, tenant in (("included", 100, "t1"), ("below", 99, "t1"),
                                  ("private", 100, "t2"), ("restricted", 100, "t1")):
        acl = {"allow_actors": ["bob"]} if name == "restricted" else {}
        ctx = DatasetAccessContext(actor_id="alice", tenant_id=tenant,
                                   permissions=frozenset({"dataset.write", "dataset.read"}))
        service.ingest_document(dataset_id="kb", source=name, text="policy approval " * 20,
                                tenant_id=tenant, access_context=ctx, chunk_strategy="fixed",
                                metadata={"amount": amount, "start": "2024-02-29", "acl": acl})
    params = dict(query="policy", tenant_id="t1", access_context=_ctx(), metadata_filter=policy(),
                  retrieval_mode=mode)
    result = service.query(dataset_id="kb", **params)
    assert result["chunks"] and {r["metadata"]["source"] for r in result["chunks"]} == {"included"}
    result = service.multi_answer(dataset_ids=["kb", "empty"], llm_call=lambda *_: "policy [1]", **params)
    assert {r["metadata"]["source"] for r in result["chunks"]} == {"included"}
    events = [row async for row in service.stream_answer(dataset_id="kb", **params)]
    evidence = next(row["data"]["chunks"] for row in events if "chunks" in row["data"])
    assert {r["metadata"]["source"] for r in evidence} == {"included"}


def test_sqlite_vector_filters_before_top_k_and_latest(tmp_path):
    backend = DatasetVectorSQLiteIndex(tmp_path / "vector.db")
    rows = []
    for n, (amount, tenant, version) in enumerate([(80, "t1", 4), (100, "t1", 1), (150, "t2", 8)]):
        rows.append(RetrievedChunk(text="policy", score=0., source="policy", chunk_index=n,
                                   char_start=n, char_end=n + 1,
                                   metadata={"document_id": str(n), "source": "policy", "tenant_id": tenant,
                                             "document_version": version, "amount": amount, "dept": "finance", "tags": ["approved"],
                                             "_embedding": [0., 1.] if n == 1 else [1., 0.]}))
    backend.replace_dataset("kb", rows)
    for version in ("", "latest"):
        found = backend.query("kb", [1., 0.], top_k=1, tenant_id="t1", version=version,
                              metadata_filter={**policy(), "tags": ["approved", "legacy"]})
        assert [r.metadata["document_id"] for r in found] == ["1"]
