"""Unanswered-question log kept beside the dataset snapshot.

Mature knowledge bases keep a bounded list of questions that retrieved no
evidence so operators can add the missing documents. Frequent repeats collapse
into one row with a counter instead of growing without bound.
"""

from __future__ import annotations

import builtins
from pathlib import Path
from typing import Any

from filelock import FileLock

from app.application.dataset_rag.models import _utc_now_iso
from app.application.dataset_rag.repository import (
    load_dataset_rows,
    make_dataset_row_room,
    write_dataset_snapshot,
)

_MAX_ROWS_PER_DATASET = 500


class DatasetQueryGapStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = FileLock(path.with_suffix(path.suffix + ".lock"))

    def record(self, *, dataset_id: str, tenant_id: str, query: str) -> None:
        text = " ".join(query.split())[:500]
        if not text:
            return
        key = text.casefold()
        now = _utc_now_iso()
        with self._lock:
            payload = load_dataset_rows(self.path)
            rows = payload.setdefault(dataset_id, [])
            for row in rows:
                if row.get("tenant_id") == tenant_id and str(row.get("key") or "") == key:
                    row["count"] = int(row.get("count") or 1) + 1
                    row["last_at"] = now
                    write_dataset_snapshot(self.path, payload)
                    return
            if not make_dataset_row_room(rows, tenant_id, _MAX_ROWS_PER_DATASET):
                return
            rows.append(
                {
                    "key": key,
                    "query": text,
                    "tenant_id": tenant_id,
                    "count": 1,
                    "created_at": now,
                    "last_at": now,
                }
            )
            write_dataset_snapshot(self.path, payload)

    def list(
        self, *, dataset_id: str, tenant_id: str = "", limit: int = 20
    ) -> builtins.list[dict[str, Any]]:
        rows = [
            dict(row)
            for row in load_dataset_rows(self.path).get(dataset_id, [])
            if not tenant_id or row.get("tenant_id") == tenant_id
        ]
        rows.sort(
            key=lambda row: (int(row.get("count") or 0), str(row.get("last_at") or "")),
            reverse=True,
        )
        return rows[: max(1, min(limit, 100))]

    def clear(self, *, dataset_id: str, tenant_id: str = "") -> int:
        with self._lock:
            payload = load_dataset_rows(self.path)
            rows = payload.get(dataset_id, [])
            kept = [row for row in rows if tenant_id and row.get("tenant_id") != tenant_id]
            removed = len(rows) - len(kept)
            if kept:
                payload[dataset_id] = kept
            else:
                payload.pop(dataset_id, None)
            write_dataset_snapshot(self.path, payload)
        return removed
