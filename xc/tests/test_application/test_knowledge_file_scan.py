import hashlib
import json
import subprocess
from unittest.mock import Mock

import pytest

from app.application.dataset_rag.models import DatasetAccessContext
from app.application.dataset_rag_app_service import DatasetRagApplicationService
from app.infrastructure.document_parsing import file_scan
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


@pytest.fixture
def lane(tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_KNOWLEDGE_SCAN_SCOPES", '{"tenant":["books"]}')
    monkeypatch.setenv("AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    source = tmp_path / "notes.txt"
    source.write_text("verified original notes")
    service = DatasetRagApplicationService(
        embedder=lambda text: [1.0, 0.0],
        storage_path=tmp_path / "store.json",
        allowed_roots=[tmp_path],
        rebuild_workers_enabled=False,
    )
    access = DatasetAccessContext(
        actor_id="operator", tenant_id="tenant", permissions=frozenset({"dataset.write"})
    )

    def ingest(**kwargs):
        args = {
            "dataset_id": "books",
            "file_path": str(source),
            "access_context": access,
            "metadata": {"file_scan": {"status": "clean", "audit_id": 123}},
        }
        return service.ingest_document(**{**args, **kwargs})

    return service, source, ingest


@pytest.mark.parametrize("status", ["detected", "timeout", "unscannable", "unavailable"])
def test_nonclean_input_never_reaches_parser_or_storage(lane, monkeypatch, status):
    service, source, ingest = lane
    monkeypatch.setattr(file_scan, "_scan", lambda path: (status, "test-engine"))
    parse = Mock(side_effect=AssertionError("blocked bytes reached parser"))
    monkeypatch.setattr(service._parser, "_extract_file_text", parse)
    response = ingest()
    assert not response["success"] and response["file_scan"]["status"] == status
    assert response["file_scan"]["sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
    audit = json.loads((source.parent / "audit.jsonl").read_text())
    assert audit["audit_id"] == response["file_scan"]["audit_id"]
    assert audit["details"]["tenant_id"] == "tenant" and str(source) not in str(audit)
    assert not service._repository.datasets
    parse.assert_not_called()


def test_private_scan_snapshot_and_repeat_share_one_document(lane, monkeypatch):
    service, source, ingest = lane
    paths = []

    def scan(path):
        paths.append(path)
        assert path != source and path.read_bytes() == source.read_bytes()
        return "clean", "test-engine"

    monkeypatch.setattr(file_scan, "_scan", scan)
    parser = Mock(wraps=service._parser._extract_file_text)
    monkeypatch.setattr(service._parser, "_extract_file_text", parser)
    first, second = ingest(), ingest()
    assert first["success"] and second["duplicate"]
    assert first["file_scan"]["audit_id"] != 123
    assert first["document"]["document_id"] == second["document"]["document_id"]
    assert [call.args[0] for call in parser.call_args_list] == paths
    assert all(not path.exists() for path in paths)


def test_unauthorized_or_unselected_does_not_invoke_adapter(lane, monkeypatch):
    service, source, ingest = lane
    scan = Mock(side_effect=AssertionError("scan called"))
    monkeypatch.setattr(file_scan, "_scan", scan)
    denied = ingest(access_context=DatasetAccessContext(actor_id="x", tenant_id="tenant"))
    assert denied["success"] is False
    assert ingest(dataset_id="other")["file_scan"] == {"status": "not_scanned"}
    result = ingest(text="inline text", file_path="")
    assert result["success"] and "file_scan" not in result["document"]["metadata"]
    scan.assert_not_called()


def test_changed_source_and_missing_audit_fail_closed(lane, monkeypatch):
    service, source, ingest = lane

    def replace(path):
        source.write_text("replacement")
        return "clean", "test-engine"

    monkeypatch.setattr(file_scan, "_scan", replace)
    assert ingest()["file_scan"]["status"] == "source_changed"
    monkeypatch.setattr(file_scan, "_scan", lambda _: ("clean", "test-engine"))
    monkeypatch.delenv("AUDIT_LOG_PATH")
    assert ingest()["file_scan"]["status"] == "audit_unavailable"
    assert not service._repository.datasets


@pytest.mark.parametrize(
    "code,body,expected",
    [
        (0, "ok", "clean"),
        (1, "FOUND", "detected"),
        (0, "unscanned", "unscannable"),
        (2, "error", "unscannable"),
    ],
)
def test_clamscan_requires_explicit_file_verdict_and_version(
    tmp_path, monkeypatch, code, body, expected
):
    scanner, document = tmp_path / "scanner", tmp_path / "file.txt"
    scanner.touch()
    monkeypatch.setenv("XCAGI_KNOWLEDGE_CLAMSCAN", str(scanner))
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if "--version" in args:
            return subprocess.CompletedProcess(args, 0, b"ClamAV 1.4.3/123/DATE\n", b"")
        report = f"{document}: OK" if body == "ok" else body
        return subprocess.CompletedProcess(args, code, report.encode(), b"")

    monkeypatch.setattr(file_scan.subprocess, "run", run)
    assert file_scan._scan(document) == (expected, "ClamAV 1.4.3/123")
    assert "--alert-exceeds-max=yes" in calls[1] and "--alert-encrypted=yes" in calls[1]


def test_changed_while_parsing_cannot_replace_existing_version(lane, monkeypatch):
    service, source, ingest = lane
    monkeypatch.setattr(file_scan, "_scan", lambda _: ("clean", "test-engine"))
    original = ingest()["document"]
    parser = service._parser._extract_file_text

    def parse_then_replace(path):
        result = parser(path)
        source.write_text("new contents")
        return result

    monkeypatch.setattr(service._parser, "_extract_file_text", parse_then_replace)
    assert ingest()["file_scan"]["status"] == "source_changed"
    state = service._repository.datasets["books"]
    assert [doc.to_dict() for doc in state.documents.values()] == [original]


def test_staged_upload_digest_is_verified_before_scanning(lane, monkeypatch):
    service, source, ingest = lane
    staged = source.parent / "capability-inputs" / "knowledge" / "actor" / ("a" * 64 + ".txt")
    staged.parent.mkdir(parents=True)
    staged.write_text("changed after HTTP staging")
    scan = Mock(side_effect=AssertionError("unexpected scan"))
    monkeypatch.setattr(file_scan, "_scan", scan)
    assert ingest(file_path=str(staged))["file_scan"]["status"] == "source_changed"
    scan.assert_not_called()


def test_missing_scanner_and_malformed_policy_are_explicit(lane, monkeypatch):
    _, source, ingest = lane
    monkeypatch.setenv("XCAGI_KNOWLEDGE_CLAMSCAN", str(source.parent / "not-installed"))
    assert ingest()["file_scan"]["status"] == "unavailable"
    monkeypatch.setenv("XCAGI_KNOWLEDGE_SCAN_SCOPES", '{"tenant":"books"}')
    assert ingest()["file_scan"]["status"] == "invalid_policy"


def test_rotation_between_version_and_scan_blocks(monkeypatch, tmp_path):
    scanner = tmp_path / "clamscan"
    scanner.touch()
    monkeypatch.setenv("XCAGI_KNOWLEDGE_CLAMSCAN", str(scanner))
    target = tmp_path / "test.txt"
    replies = iter(
        (b"ClamAV 1.5.5/123/date", str(target).encode() + b": OK", b"ClamAV 1.5.5/124/date")
    )
    monkeypatch.setattr(
        file_scan.subprocess,
        "run",
        lambda args, **kw: subprocess.CompletedProcess(args, 0, next(replies), b""),
    )
    assert file_scan._scan(target) == ("unavailable", "")


@pytest.mark.parametrize("transport", ["multipart", "s3"])
def test_authorized_http_file_transports_use_the_same_scan(
    lane, monkeypatch, trusted_actor, transport
):
    import logging

    from fastapi import FastAPI
    from fastapi.responses import JSONResponse
    from fastapi.testclient import TestClient

    from app.fastapi_routes.domains.agent.route_support import request_runtime_context
    from app.fastapi_routes.knowledge.document_routes import DocumentRoutes
    from app.fastapi_routes.knowledge.uploads import DocumentUpload
    from app.infrastructure.auth.agent_mod_scope import agent_dataset_access_context
    from app.infrastructure.document_parsing.object_store import FetchedObject

    service, source, _ = lane
    actor = trusted_actor(tenant_id=7, permissions=["dataset.write"])
    monkeypatch.setenv("XCAGI_KNOWLEDGE_SCAN_SCOPES", '{"7":["books"]}')
    monkeypatch.setattr("app.utils.path_io.upload_helpers.get_upload_dir", lambda: source.parent)
    payload = b"ordinary text from staged object"
    monkeypatch.setattr(
        "app.infrastructure.document_parsing.object_store.fetch_object",
        lambda uri: FetchedObject(bucket="local", key="doc.txt", filename="doc.txt", data=payload),
    )
    seen = []

    def scan(path):
        seen.append(path.read_bytes())
        return "detected", "test-engine"

    monkeypatch.setattr(file_scan, "_scan", scan)

    def dispatch(*, request, params, **kwargs):
        access = agent_dataset_access_context(request_runtime_context(request))
        return JSONResponse(service.ingest_document(**params, access_context=access))

    upload = DocumentUpload(
        dispatch=dispatch,
        extensions=frozenset({".txt"}),
        max_bytes=4096,
        logger=logging.getLogger(__name__),
    )
    routes = DocumentRoutes(dispatch=lambda: dispatch, uploads=lambda: upload)
    app = FastAPI()
    app.include_router(routes.ingestion)
    client = TestClient(app, headers=actor.headers)
    if transport == "s3":
        response = client.post("/datasets/books/documents", json={"s3_uri": "s3://local/doc.txt"})
    else:
        response = client.post(
            "/datasets/books/documents/upload", files={"file": ("doc.txt", payload, "text/plain")}
        )
    verdict = response.json()["file_scan"]
    assert verdict["status"] == "detected" and verdict["tenant_id"] == "7"
    assert verdict["sha256"] == hashlib.sha256(payload).hexdigest()
    assert seen == [payload] and not service._repository.datasets
