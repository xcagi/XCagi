"""Knowledge document write vs vector-index status (not interchangeable)."""

from __future__ import annotations

from typing import Any

from app.utils.operational_errors import RECOVERABLE_ERRORS


def _knowledge_index_meta(kb_receipt: dict[str, Any], tenant_id: int | str) -> dict[str, Any]:
    """Only the target document's committed receipt can establish vector coverage."""
    rag_enabled: bool | None = None
    try:
        from app.infrastructure.rag import is_rag_enabled

        rag_enabled = bool(is_rag_enabled())
    except RECOVERABLE_ERRORS:
        pass
    meta: dict[str, Any] = {
        "rag_enabled": rag_enabled,
        "embedding_count": None,
        "embedding_chunk_count": None,
        "index_status": "unknown",
        "vector_backend_sync_status": "unverified",
    }
    if kb_receipt.get("action") not in {"new", "update"}:
        meta["index_status"] = "not_written"
        return meta
    after = kb_receipt.get("after")
    index = kb_receipt.get("index_receipt")
    if not isinstance(after, dict) or not isinstance(index, dict):
        return meta
    doc_id = after.get("document_id")
    version = after.get("version")
    if (
        not isinstance(doc_id, str)
        or not doc_id
        or doc_id != kb_receipt.get("match_ref")
        or doc_id != index.get("document_id")
        or index.get("tenant_id") != str(tenant_id)
        or str(kb_receipt.get("tenant_id")) != str(tenant_id)
        or type(version) is not int
        or version < 1
        or type(index.get("version")) is not int
        or index["version"] != version
    ):
        return meta
    count, total = index.get("embedding_count"), index.get("chunk_count")
    if type(count) is not int or type(total) is not int or not 0 <= count <= total:
        return meta
    sync = index.get("vector_backend_sync_status")
    meta.update(
        embedding_count=count,
        embedding_chunk_count=total,
        index_status="none" if count == 0 else "complete" if count == total else "partial",
        vector_backend_sync_status=(
            sync if sync in ("synced", "failed", "disabled") else "unverified"
        ),
    )
    return meta


def enrich_knowledge_progress(
    kb_receipt: dict[str, Any],
    tenant_id: int | str,
    progress_factory,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Split document write from vector index in receipt + progress payload."""
    rag_meta = _knowledge_index_meta(kb_receipt, tenant_id)
    kb_receipt = {
        **kb_receipt,
        "document_written": kb_receipt.get("action") in {"new", "update"},
        **rag_meta,
    }
    if kb_receipt.get("action") == "skip":
        kb_message = str(kb_receipt.get("reason") or "知识库跳过写入")
    elif kb_receipt.get("document_written"):
        status = rag_meta["index_status"]
        if rag_meta["rag_enabled"] is False:
            kb_message = "文档已写入；语义检索未启用（不等于文档未写入）"
        elif status == "unknown":
            kb_message = "文档已写入；本次文档向量状态待核对"
        elif status == "none":
            kb_message = "文档已写入；本次文档尚未保存向量"
        elif status == "partial":
            kb_message = "文档已写入；本次文档仅部分分块保存向量"
        else:
            kb_message = "文档已写入；本次文档分块向量已保存"
        if rag_meta["vector_backend_sync_status"] == "failed":
            kb_message += "；向量后端同步失败"
        if rag_meta["rag_enabled"] is None:
            kb_message += "；语义检索配置待核对"
    else:
        kb_message = str(kb_receipt.get("reason") or "知识库未写入文档")
    kb_done = progress_factory(
        "done" if kb_receipt.get("action") != "skip" else "skipped",
        100,
        message=kb_message,
    )
    kb_done["document_written"] = bool(kb_receipt.get("document_written"))
    kb_done.update(rag_meta)
    return kb_receipt, kb_done, rag_meta


def business_completion_from_run(
    run: dict[str, Any],
    progress_factory,
) -> tuple[str, dict[str, Any]]:
    """Map ETL completed runs with 0 written rows to completed_empty (not applied)."""
    summary_raw = run.get("summary")
    summary: dict[str, Any] = summary_raw if isinstance(summary_raw, dict) else {}
    executed = int(summary.get("executed") or run.get("executed_rows") or 0)
    written = (
        executed
        + int(summary.get("new") or run.get("new_rows") or 0)
        + int(summary.get("update") or run.get("update_rows") or 0)
    )
    receipt_raw = run.get("receipt")
    receipt: dict[str, Any] = receipt_raw if isinstance(receipt_raw, dict) else {}
    if written <= 0 and not receipt.get("rows_written"):
        return (
            "completed_empty",
            progress_factory(
                "done",
                100,
                message="执行结束但未写入任何业务行（无报错≠已入库）",
            ),
        )
    return "applied", progress_factory("done", 100, message="业务写入已完成")


def is_partial_business_receipt(run: dict[str, Any]) -> bool:
    """Recognize the attendance worker's known, partially committed terminal outcome."""
    summary = run.get("summary")
    return (
        run.get("status") == "partial"
        and run.get("target_type") == "attendance"
        and isinstance(summary, dict)
        and all(
            type(summary.get(key)) is int and summary[key] >= 0
            for key in ("executed", "new", "update", "error")
        )
        and summary["executed"] > 0
        and summary["error"] > 0
    )
