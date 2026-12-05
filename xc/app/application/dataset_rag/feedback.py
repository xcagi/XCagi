"""Answer feedback records kept beside the dataset snapshot."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

from filelock import FileLock

from app.application.dataset_rag.models import _utc_now_iso
from app.application.dataset_rag.repository import (
    load_dataset_rows,
    make_dataset_row_room,
    write_dataset_snapshot,
)

FEEDBACK_RATINGS = frozenset({"up", "down"})
_MAX_RECORDS_PER_DATASET = 2000


class DatasetFeedbackStore:
    """Append answer feedback per dataset without rewriting the dataset snapshot."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = FileLock(path.with_suffix(path.suffix + ".lock"))

    def record(
        self,
        *,
        dataset_id: str,
        tenant_id: str,
        rating: str,
        query: str = "",
        answer: str = "",
        comment: str = "",
        citations: list[dict[str, Any]] | None = None,
        actor_id: str = "",
    ) -> dict[str, Any]:
        if rating not in FEEDBACK_RATINGS:
            raise ValueError("rating must be 'up' or 'down'")
        record = {
            "feedback_id": f"fb_{uuid4().hex[:12]}",
            "dataset_id": dataset_id,
            "tenant_id": tenant_id,
            "actor_id": actor_id,
            "rating": rating,
            "query": query.strip()[:2000],
            "answer": answer.strip()[:4000],
            "comment": comment.strip()[:1000],
            "citations": _bounded_citations(citations),
            "created_at": _utc_now_iso(),
        }
        with self._lock:
            payload = load_dataset_rows(self.path)
            rows = payload.setdefault(dataset_id, [])
            if not make_dataset_row_room(rows, tenant_id, _MAX_RECORDS_PER_DATASET):
                raise ValueError("dataset feedback capacity reached")
            rows.append(record)
            write_dataset_snapshot(self.path, payload)
        return record

    def summary(self, *, dataset_id: str, tenant_id: str = "", limit: int = 20) -> dict[str, Any]:
        rows = [
            row
            for row in load_dataset_rows(self.path).get(dataset_id, [])
            if not tenant_id or row.get("tenant_id") == tenant_id
        ]
        up = sum(1 for row in rows if row.get("rating") == "up")
        down = sum(1 for row in rows if row.get("rating") == "down")
        rated = up + down
        return {
            "total": rated,
            "up": up,
            "down": down,
            "satisfaction": round(up / rated, 4) if rated else None,
            "latest": list(reversed(rows[-max(1, min(limit, 100)) :])),
        }


def _bounded_citations(citations: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    bounded: list[dict[str, Any]] = []
    for row in (citations or [])[:10]:
        if not isinstance(row, dict):
            continue
        bounded.append(
            {
                "source": str(row.get("source") or "")[:300],
                "chunk_index": row.get("chunk_index")
                if isinstance(row.get("chunk_index"), int)
                else None,
                "score": float(row.get("score") or 0.0),
            }
        )
    return bounded
