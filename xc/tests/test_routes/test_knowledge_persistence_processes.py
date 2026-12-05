"""The legacy HTTP contract and an earlier Persy snapshot survive a worker restart."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

_PREFIX = "/api/knowledge/v1"
_ARCHIVE = "Archived handbook: azurite reference."
_CURRENT = "Shipping checklist: malachite reference."


def _historical_snapshot() -> dict:
    # Format emitted by the original legacy-to-Persy mirror. Seed the wire format
    # directly so changing the current writer cannot accidentally modernize the fixture.
    metadata = {
        "tenant_id": "tenant-a",
        "document_version": 1,
        "entrypoint": "legacy_ingest_mirror",
    }
    document = {
        "document_id": "archive-id",
        "source": "handbook",
        "parser": "text",
        "version": 1,
        "version_label": "v1",
        "text_length": len(_ARCHIVE),
        "chunk_count": 1,
        "tenant_id": "tenant-a",
        "metadata": metadata,
    }
    chunk = {
        "text": _ARCHIVE,
        "source": "handbook",
        "chunk_index": 0,
        "char_start": 0,
        "char_end": len(_ARCHIVE),
        "metadata": {**metadata, "document_id": "archive-id"},
    }
    dataset = {
        "dataset_id": "persy-knowledge",
        "documents": {"archive-id": document},
        "chunks": [chunk],
        "index": {},
        "rebuild_jobs": {},
    }
    return {"version": 1, "datasets": {"persy-knowledge": dataset}}


def _worker(role: str) -> None:
    from app.fastapi_routes.knowledge_v1 import router

    app = FastAPI()
    app.include_router(router)
    headers = {
        "X-Dataset-Tenant-ID": "tenant-a",
        "X-Dataset-Actor-ID": "alice",
        "X-Dataset-Permissions": "dataset.read,dataset.write",
    }
    with TestClient(app, headers=headers) as client:
        if role == "write":
            response = client.post(
                f"{_PREFIX}/ingest",
                json={"text": _CURRENT, "source": "shipping", "chunk_strategy": "fixed"},
            )
            assert response.status_code == 200, response.text
            receipt = response.json()
            assert receipt["success"] and receipt["chunk_count"] == 1, receipt
            return

        for query, expected in (("azurite", _ARCHIVE), ("malachite", _CURRENT)):
            response = client.post(f"{_PREFIX}/query", json={"query": query})
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["success"] and expected in [c["text"] for c in result["chunks"]], result

        status = client.get(f"{_PREFIX}/status")
        assert status.status_code == 200, status.text
        assert status.json()["indexed_sources"] == status.json()["indexed_chunks"] == 2

        other = client.post(
            f"{_PREFIX}/query",
            headers={"X-Dataset-Tenant-ID": "tenant-b", "X-Dataset-Actor-ID": "bob"},
            json={"query": "malachite"},
        )
        assert other.status_code == 200, other.text
        assert other.json()["success"] and other.json()["chunks"] == [], other.text


def test_legacy_http_queries_preexisting_and_new_documents_after_process_restart(
    tmp_path: Path,
) -> None:
    store = tmp_path / "datasets.json"
    store.write_text(json.dumps(_historical_snapshot()), encoding="utf-8")
    env = {
        **os.environ,
        "DATASET_RAG_STORE_PATH": str(store),
        "DATASET_RAG_VECTOR_BACKEND": "sqlite",
        "DATASET_RAG_VECTOR_INDEX_PATH": str(tmp_path / "vectors.sqlite"),
        "XCAGI_DATA_DIR": str(tmp_path / "app-data"),
        "DATABASE_URL": f"sqlite:///{tmp_path / 'app.sqlite'}",
        "XCAGI_TESTING": "1",
        "FHD_EMBEDDING_MODE": "disabled",
        "FHD_RERANKER_MODE": "disabled",
        "XCAGI_KB_AUTO_QUESTIONS": "0",
        "XCAGI_KB_ANSWER_LLM": "off",
        "XCAGI_PRODUCT_SKU": "personal",
        "XCAGI_DESKTOP_MODE": "0",
    }
    for role in ("write", "read"):
        result = subprocess.run(
            [sys.executable, "-m", __name__, role],
            cwd=Path(__file__).resolve().parents[2],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr


if __name__ == "__main__":
    _worker(sys.argv[1])
