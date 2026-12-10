"""本机文件只读授权：路径边界、授权生命周期与增量索引。"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from app.application.local_file_access import indexer, paths, service
from app.infrastructure.tenant_scope import tenant_scope
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def _grant(root, mode="folder"):
    return SimpleNamespace(id=1, owner_user_id=1, mode=mode, root_path=str(root), is_active=True)


def _write(path, text="hello"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_resolve_allows_file_inside_grant_root(tmp_path):
    allowed = _write(tmp_path / "docs" / "a.txt")
    assert paths.resolve_authorized_path(_grant(tmp_path), allowed) == allowed.resolve()


def test_resolve_rejects_sibling_prefix(tmp_path):
    root = tmp_path / "work"
    outside = _write(tmp_path / "work-other" / "a.txt")
    root.mkdir()
    with pytest.raises(paths.LocalFilePathError):
        paths.resolve_authorized_path(_grant(root), outside)


def test_resolve_rejects_symlink_escape(tmp_path):
    root = tmp_path / "work"
    root.mkdir()
    outside = _write(tmp_path / "secret.txt")
    link = root / "escape.txt"
    os.symlink(outside, link)
    with pytest.raises(paths.LocalFilePathError):
        paths.resolve_authorized_path(_grant(root), link)


@pytest.mark.parametrize(
    "relative",
    [".ssh/id_rsa.txt", "node_modules/pkg/readme.md", "docs/.env", "keys/server.pem"],
)
def test_resolve_rejects_sensitive_paths(tmp_path, relative):
    target = _write(tmp_path / relative)
    with pytest.raises(paths.LocalFilePathError):
        paths.resolve_authorized_path(_grant(tmp_path), target)


def test_resolve_rejects_unsupported_suffix_and_oversize(tmp_path, monkeypatch):
    binary = _write(tmp_path / "app.bin")
    with pytest.raises(paths.LocalFilePathError):
        paths.resolve_authorized_path(_grant(tmp_path), binary)

    monkeypatch.setattr(paths, "MAX_FILE_BYTES", 4)
    big = _write(tmp_path / "big.txt", "0123456789")
    with pytest.raises(paths.LocalFilePathError):
        paths.resolve_authorized_path(_grant(tmp_path), big)


def test_iter_candidate_files_skips_denied_and_unknown_types(tmp_path):
    _write(tmp_path / "good.md", "a")
    _write(tmp_path / "skip.bin", "a")
    _write(tmp_path / ".ssh" / "id_rsa.txt", "a")
    found = [item.relative_path for item in paths.iter_candidate_files(tmp_path)]
    assert found == ["good.md"]


def test_create_list_and_revoke_grant(tmp_path, monkeypatch):
    monkeypatch.setattr(indexer, "request_purge", lambda *_args: False)
    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        assert grant["is_active"] is True
        assert [row["id"] for row in service.list_grants(owner_id=7, tenant=1)] == [grant["id"]]
        assert service.list_grants(owner_id=8, tenant=1) == []

        file_path = _write(tmp_path / "note.txt")
        loaded = service.grant_for_read(owner_id=7, tenant=1, grant_id=grant["id"])
        assert service.assert_readable(loaded, file_path) == file_path.resolve()

        service.revoke_grant(owner_id=7, tenant=1, grant_id=grant["id"])
        with pytest.raises(service.LocalFileAccessError):
            service.grant_for_read(owner_id=7, tenant=1, grant_id=grant["id"])


def test_full_disk_requires_macos_permission(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "detect_full_disk_access", lambda: "denied")
    with tenant_scope(1), pytest.raises(service.LocalFileAccessError) as exc:
        service.create_grant(owner_id=7, tenant=1, mode="full_disk", root_path=str(tmp_path))
    assert exc.value.code == "local_file_full_disk_denied"


def test_indexer_indexes_updates_and_cleans_up(tmp_path, monkeypatch):
    calls: list[tuple] = []

    class FakeService:
        def ingest_document(self, **kwargs):
            calls.append(("ingest", kwargs["document_id"]))
            # 知识库可能改写 document_id；索引必须保存回执里的真实 id 才能删除。
            return {"success": True, "document": {"document_id": "doc_receipt"}}

        def delete_document(self, dataset_id, document_id, **_kwargs):
            calls.append(("delete", document_id))
            return {"success": True}

    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service",
        lambda: FakeService(),
    )

    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        doc = _write(tmp_path / "手册.txt", "第一版")
        indexer._sync_grant(grant["id"], 7, 1)
        rows = indexer._existing_document(grant["id"], 7, 1, str(doc.resolve()))
        assert rows is not None and rows.status == "indexed"
        assert rows.document_id == "doc_receipt"
        assert [call[0] for call in calls] == ["ingest"]
        first_digest = rows.sha256

        doc.write_text("第二版", encoding="utf-8")
        indexer._sync_grant(grant["id"], 7, 1)
        rows = indexer._existing_document(grant["id"], 7, 1, str(doc.resolve()))
        assert rows.sha256 != first_digest
        assert [call[0] for call in calls] == ["ingest", "ingest"]

        doc.unlink()
        indexer._sync_grant(grant["id"], 7, 1)
        rows = indexer._existing_document(grant["id"], 7, 1, str(doc.resolve()))
        assert rows.status == "deleted"
        assert calls[-1][0] == "delete"


@pytest.mark.parametrize("receipt", [{"success": False, "message": "写入被拒绝"}, None, "invalid"])
def test_indexer_records_failure_and_retries_same_document(tmp_path, monkeypatch, receipt):
    failed_path = _write(tmp_path / "failed.txt")
    other_path = _write(tmp_path / "other.txt")
    failures = {str(failed_path): receipt}
    calls: list[tuple[str, str]] = []

    class FakeService:
        def ingest_document(self, **kwargs):
            calls.append((kwargs["source"], kwargs["document_id"]))
            if kwargs["source"] in failures:
                return failures[kwargs["source"]]
            return {"success": True, "document": {"document_id": kwargs["document_id"]}}

    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service",
        lambda: FakeService(),
    )
    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        indexer._sync_grant(grant["id"], 7, 1)
        failed = indexer._existing_document(grant["id"], 7, 1, str(failed_path))
        other = indexer._existing_document(grant["id"], 7, 1, str(other_path))
        assert failed.status == "error" and failed.attempt_count == 1
        assert failed.last_error == (
            receipt["message"] if isinstance(receipt, dict) else "知识库写入失败"
        )
        assert other.status == "indexed"
        status = service.get_grant(owner_id=7, tenant=1, grant_id=grant["id"])
        assert (status.scan_status, status.error_count, status.indexed_count) == ("ready", 1, 1)

        failures.clear()
        indexer._sync_grant(grant["id"], 7, 1)
        retried = indexer._existing_document(grant["id"], 7, 1, str(failed_path))
        assert retried.status == "indexed" and retried.attempt_count == 0
        assert retried.last_error == ""
        failed_ids = [document_id for source, document_id in calls if source == str(failed_path)]
        assert len(failed_ids) == 2 and failed_ids[0] == failed_ids[1] == retried.document_id
        assert retried.document_id
        assert [source for source, _ in calls].count(str(other_path)) == 1
        status = service.get_grant(owner_id=7, tenant=1, grant_id=grant["id"])
        assert (status.scan_status, status.error_count, status.indexed_count) == ("ready", 0, 1)
        assert status.skipped_count == 1


@pytest.mark.parametrize("error", [RuntimeError("unexpected"), TypeError("unexpected")])
def test_indexer_does_not_classify_programming_error_as_ingest_failure(
    tmp_path, monkeypatch, error
):
    path = _write(tmp_path / "note.txt")

    class FakeService:
        def ingest_document(self, **_kwargs):
            raise error

    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service",
        lambda: FakeService(),
    )
    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        with pytest.raises(type(error)) as caught:
            indexer._sync_grant(grant["id"], 7, 1)
        assert caught.value is error
        assert indexer._existing_document(grant["id"], 7, 1, str(path)) is None


def test_automatic_file_sources_require_current_device_and_active_owner(tmp_path, monkeypatch):
    from app.db.models.local_file import LocalFileGrant
    from app.db.models.user import User
    from app.db.session import get_db

    monkeypatch.setattr("app.utils.deployment.is_desktop_mode", lambda: True)
    monkeypatch.setattr(
        "app.utils.device_system.device_identity.get_stable_device_id", lambda: "local-device"
    )
    monkeypatch.setattr(
        "app.infrastructure.enterprise_cognition_events.install_source_observer", lambda: None
    )
    scheduled = []
    monkeypatch.setattr(indexer, "request_sync", lambda *args: scheduled.append(args) or True)
    with tenant_scope(1), get_db() as db:
        db.add(User(id=807, username="file-owner", password="hash", tenant_id=1, is_active=True))
        for device, active in (
            ("local-device", True),
            ("remote-device", True),
            ("", True),
            ("local-device", False),
        ):
            db.add(
                LocalFileGrant(
                    owner_user_id=807,
                    device_id=device,
                    root_path=str(tmp_path / str(len(db.new))),
                    is_active=active,
                )
            )
        db.commit()
        local = (
            db.query(LocalFileGrant)
            .filter(LocalFileGrant.device_id == "local-device", LocalFileGrant.is_active.is_(True))
            .one()
        )
        expected = (local.id, 807, 1)
    status = indexer.schedule_local_file_observations()
    assert scheduled == [expected]
    assert status["unbound_grants"] == 1
    assert status["status"] == "device_binding_required"
    monkeypatch.setattr("app.utils.deployment.is_desktop_mode", lambda: False)
    scheduled.clear()
    assert indexer.schedule_local_file_observations()["status"] == "not_desktop"
    assert scheduled == []


def test_new_grants_bind_host_without_adopting_foreign_grant(tmp_path, monkeypatch):
    monkeypatch.setattr("app.utils.deployment.is_desktop_mode", lambda: True)
    monkeypatch.setattr(
        "app.utils.device_system.device_identity.get_stable_device_id", lambda: "local-device"
    )
    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        assert grant["device_id"] == "local-device"
        monkeypatch.setattr(
            "app.utils.device_system.device_identity.get_stable_device_id", lambda: "other-device"
        )
        with pytest.raises(service.LocalFileAccessError) as exc:
            service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        assert exc.value.code == "local_file_device_mismatch"
        assert (
            service.get_grant(owner_id=7, tenant=1, grant_id=grant["id"]).device_id
            == "local-device"
        )
        assert not indexer._still_active(grant["id"], 7, 1)


@pytest.mark.usefixtures("trusted_actor")
def test_file_change_evidence_survives_bus_outage_and_duplicate_signals(tmp_path, monkeypatch):
    import json

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    from app.application.local_file_access import indexer as observation
    from app.db.models.neuro_event_log import NeuroEventLog
    from app.db.session import get_host_db
    from app.infrastructure import enterprise_cognition_events as sources
    from app.neuro_bus.events.events_base import NeuroEvent

    class Dataset:
        def ingest_document(self, **kwargs):
            return {"success": True, "document": {"document_id": kwargs["document_id"]}}

        def delete_document(self, *args, **kwargs):
            return {"success": True}

    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service", Dataset
    )
    monkeypatch.setattr(
        "app.neuro_bus.application_neuro_bridge.publish_neuro_event", lambda *args: False
    )
    sources.install_source_observer()
    try:
        with tenant_scope(1):
            grant = service.create_grant(
                owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path)
            )
            path = _write(tmp_path / "observed.txt", "first")
            indexer._sync_grant(grant["id"], 7, 1)
            path.write_text("second", encoding="utf-8")
            indexer._sync_grant(grant["id"], 7, 1)
            path.unlink()
            indexer._sync_grant(grant["id"], 7, 1)
        with get_host_db() as db:
            rows = (
                db.query(NeuroEventLog)
                .filter(NeuroEventLog.event_type == observation.FILE_EVENT)
                .order_by(NeuroEventLog.id)
                .all()
            )
            assert len(rows) == 3
            assert all(row.side_effect == "observation_pending" for row in rows)
            bodies = [json.loads(row.payload) for row in rows]
            for row, body in zip(rows, bodies, strict=True):
                envelope = body["observation"]
                assert envelope["protocol"] == "xcagi.observation.v1"
                assert envelope["sequence"] == row.id
                assert envelope["run_id"] == envelope["task_id"] == ""
                assert envelope["payload"]["evidence_scope"] == "local_file_index_row"
                assert envelope["owner_id"] == "7" and envelope["tenant_id"] == "1"
                assert envelope["evidence_refs"][0]["id"] == row.id
            assert bodies[0]["sha256"] != bodies[1]["sha256"]
            assert bodies[2]["status"] == "deleted"
            assert str(tmp_path) not in "".join(row.payload for row in rows)
            first = {**bodies[0], "event_log_id": rows[0].id}
        tampered = {**first, "tenant_id": 999}
        assert not observation.consume_file_observation(
            NeuroEvent(observation.FILE_EVENT, tampered)
        )
        assert observation.consume_file_observation(NeuroEvent(observation.FILE_EVENT, first))
        assert not observation.consume_file_observation(NeuroEvent(observation.FILE_EVENT, first))
        assert observation.reconcile_file_observations() == 2
        assert observation.reconcile_file_observations() == 0
        from app.db.models.local_file import LocalFileDocument

        with tenant_scope(1), get_host_db() as db:
            original = (
                db.query(LocalFileDocument).filter(LocalFileDocument.grant_id == grant["id"]).one()
            )
            original.status = "error"
            db.flush()
            db.rollback()
        with get_host_db() as db:
            assert (
                db.query(NeuroEventLog)
                .filter(NeuroEventLog.event_type == observation.FILE_EVENT)
                .count()
                == 3
            )
    finally:
        for name, handler in (
            ("before_commit", sources._record_inventory_sources),
            ("after_flush", sources._capture),
            ("after_flush_postexec", sources._finalize_file_observations),
            ("after_commit", sources._committed),
            ("after_soft_rollback", sources._rolled_back),
        ):
            event.remove(Session, name, handler)

def test_scan_prefetches_scoped_fingerprints_in_bounded_batches(tmp_path):
    from sqlalchemy import event
    from app.db.models.local_file import LocalFileDocument
    from app.db.session import get_db

    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        with get_db() as db:
            engine = db.get_bind()
            for i in range(501):
                path = _write(tmp_path / f"{i}.txt")
                stat = path.stat()
                db.add(LocalFileDocument(tenant_id=1, grant_id=grant["id"], owner_user_id=7,
                                         path=str(path), size_bytes=stat.st_size, mtime_ns=stat.st_mtime_ns))
            db.commit()
        statements = []

        def trace(_conn, _cursor, statement, _parameters, _context, _many):
            if "local_file_documents.path IN" in statement:
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", trace)
        try:
            observations = list(indexer._scan_candidates(tmp_path, grant["id"], 7, 1))
        finally:
            event.remove(engine, "before_cursor_execute", trace)
        assert len(statements) == 2
        assert len(observations) == 501 and all(unchanged for _, unchanged in observations)
        assert list(indexer._scan_candidates(tmp_path, grant["id"], 8, 1)) == [(None, False)]


@pytest.mark.parametrize("success", [True, False])
def test_purge_missing_projects_scoped_rows_and_preserves_receipts(tmp_path, success):
    from sqlalchemy import event

    from app.db.models.local_file import LocalFileDocument
    from app.db.session import get_db

    calls = []
    access = object()

    class FakeService:
        def delete_document(self, dataset_id, document_id, *, access_context):
            calls.append((dataset_id, document_id, access_context))
            return {"success": success}

    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        grant_id = grant["id"]
        seen = {str(tmp_path / f"{i}.txt") for i in range(501)}
        missing = str(tmp_path / "missing.txt")
        with get_db() as db:
            engine = db.get_bind()
            db.add_all(
                [
                    LocalFileDocument(
                        tenant_id=1,
                        grant_id=grant_id,
                        owner_user_id=7,
                        path=path,
                        document_id="unchanged",
                    )
                    for path in seen
                ]
            )
            for tenant, owner, name, status in [
                (1, 7, "missing.txt", "indexed"),
                (2, 7, "foreign.txt", "indexed"),
                (1, 8, "other-owner.txt", "indexed"),
                (1, 7, "already-deleted.txt", "deleted"),
            ]:
                db.add(
                    LocalFileDocument(
                        tenant_id=tenant,
                        grant_id=grant_id,
                        owner_user_id=owner,
                        path=str(tmp_path / name),
                        document_id=name,
                        status=status,
                    )
                )
            db.commit()
        statements = []

        def trace(_conn, _cursor, statement, _parameters, _context, _many):
            if statement.lstrip().upper().startswith("SELECT") and "local_file_documents" in statement:
                statements.append(statement)

        event.listen(engine, "before_cursor_execute", trace)
        try:
            indexer._purge_missing(grant_id, 7, 1, seen, FakeService(), access)
        finally:
            event.remove(engine, "before_cursor_execute", trace)
        assert calls == [(indexer.DATASET_ID, "missing.txt", access)]
        projection = statements[0].split("FROM", 1)[0]
        assert all(
            f"local_file_documents.{column}" in projection for column in ("id", "path", "document_id")
        )
        assert "local_file_documents.sha256" not in projection
        assert "local_file_documents.last_error" not in projection
        row = indexer._existing_document(grant_id, 7, 1, missing)
        assert row.status == ("deleted" if success else "error")
        assert row.last_error == ("" if success else "知识库文档清理失败")


@pytest.mark.parametrize("failure", ["false", "io", "masked"])
def test_revoked_purge_preserves_failure_and_recovers(tmp_path, monkeypatch, failure):
    from app.db.models.local_file import LocalFileDocument
    from app.db.session import get_db

    monkeypatch.setattr(indexer, "request_purge", lambda *_args: True)
    monkeypatch.setattr(indexer, "_on_current_device", lambda _grant: True)

    class Dataset:
        fail = True

        def delete_document(self, dataset_id, document_id, **_kwargs):
            if document_id == "b" and self.fail:
                if failure == "io":
                    raise OSError("temporary")
                if failure == "masked":
                    return {"success": False, "error_code": "dataset_document_not_found"}
                return {"success": False}
            if document_id == "b":
                return {
                    "success": False, "error_code": "dataset_document_not_found",
                    "dataset_id": dataset_id, "document_id": document_id,
                }
            return {"success": True}

    dataset = Dataset()
    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service", lambda: dataset
    )
    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
        with get_db() as db:
            for key in ("a", "b"):
                db.add(LocalFileDocument(
                    tenant_id=1, owner_user_id=7, grant_id=grant["id"],
                    path=str(tmp_path / key), document_id=key,
                ))
            db.commit()
    receipt = service.revoke_grant(owner_id=7, tenant=1, grant_id=grant["id"])
    assert receipt["scan_status"] == "purge_pending"
    indexer._purge_grant(grant["id"], 7, 1)
    status = indexer.status_snapshot(grant["id"], 7, 1)
    assert (status["scan_status"], status["error_count"], status["total_documents"]) == (
        "purge_error", 1, 1,
    )
    with pytest.raises(service.LocalFileAccessError) as exc:
        service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
    assert exc.value.code == "local_file_purge_pending"
    dataset.fail = False
    indexer._purge_grant(grant["id"], 7, 1)
    status = indexer.status_snapshot(grant["id"], 7, 1)
    assert (status["scan_status"], status["error_count"], status["total_documents"]) == (
        "revoked", 0, 0,
    )
    regranted = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path))
    assert regranted["is_active"]
    indexer._purge_grant(grant["id"], 7, 1)
    assert service.get_grant(owner_id=7, tenant=1, grant_id=grant["id"]).is_active


def test_revoked_purge_projects_all_scoped_targets(tmp_path, monkeypatch):
    from sqlalchemy import event

    from app.db.models.local_file import LocalFileDocument
    from app.db.session import get_db

    monkeypatch.setattr(indexer, "request_purge", lambda *_args: True)
    monkeypatch.setattr(indexer, "_on_current_device", lambda _grant: True)
    calls = []

    class Dataset:
        def delete_document(self, dataset_id, document_id, **kwargs):
            calls.append((dataset_id, document_id, kwargs["expected_metadata"]))
            return {"success": True}

    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service",
        lambda: Dataset(),
    )
    other_root = tmp_path / "other"
    other_root.mkdir()
    with tenant_scope(1):
        grant_id = service.create_grant(
            owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path)
        )["id"]
        other_id = service.create_grant(
            owner_id=7, tenant=1, mode="folder", root_path=str(other_root)
        )["id"]
        with get_db() as db:
            engine = db.get_bind()
            for tenant, owner, grant, key, status in (
                (1, 7, grant_id, "indexed", "indexed"),
                (1, 7, grant_id, "deleted", "deleted"),
                (1, 7, grant_id, "", "error"),
                (1, 7, other_id, "other-grant", "indexed"),
                (1, 8, grant_id, "other-owner", "indexed"),
                (2, 7, grant_id, "other-tenant", "indexed"),
            ):
                db.add(
                    LocalFileDocument(
                        tenant_id=tenant,
                        owner_user_id=owner,
                        grant_id=grant,
                        path=str(tmp_path / (key or "empty")),
                        document_id=key,
                        status=status,
                    )
                )
            db.commit()
    service.revoke_grant(owner_id=7, tenant=1, grant_id=grant_id)
    statements = []

    def trace(_conn, _cursor, statement, _parameters, _context, _many):
        if statement.lstrip().upper().startswith("SELECT") and "local_file_documents" in statement:
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", trace)
    try:
        indexer._purge_grant(grant_id, 7, 1)
    finally:
        event.remove(engine, "before_cursor_execute", trace)
    projection = statements[0].split("FROM", 1)[0]
    assert "local_file_documents.id" in projection
    assert "local_file_documents.document_id" in projection
    for column in ("path", "sha256", "last_error", "status", "owner_user_id", "tenant_id"):
        assert f"local_file_documents.{column}" not in projection
    assert sorted(document for _, document, _ in calls) == ["deleted", "indexed"]
    assert all(
        dataset == indexer.DATASET_ID and metadata == {"local_file": True, "grant_id": grant_id}
        for dataset, _, metadata in calls
    )
    assert indexer.status_snapshot(grant_id, 7, 1)["scan_status"] == "revoked"
    with tenant_scope(1), get_db() as db:
        assert db.query(LocalFileDocument).filter_by(grant_id=grant_id, owner_user_id=7).count() == 0
        assert db.query(LocalFileDocument).filter_by(grant_id=grant_id, owner_user_id=8).count() == 1
        assert db.query(LocalFileDocument).filter_by(grant_id=other_id).count() == 1
    with tenant_scope(2), get_db() as db:
        assert db.query(LocalFileDocument).filter_by(grant_id=grant_id, owner_user_id=7).count() == 1


def test_periodic_purge_discovery_recovers_only_bound_inactive_grants(tmp_path, monkeypatch):
    from app.db.models.local_file import LocalFileDocument, LocalFileGrant
    from app.db.models.user import User
    from app.db.session import get_db

    monkeypatch.setattr("app.utils.deployment.is_desktop_mode", lambda: True)
    monkeypatch.setattr(
        "app.utils.device_system.device_identity.get_stable_device_id", lambda: "local-device"
    )
    monkeypatch.setattr(
        "app.infrastructure.enterprise_cognition_events.install_source_observer", lambda: None
    )
    monkeypatch.setattr(indexer, "request_sync", lambda *_args: False)
    queued = []
    monkeypatch.setattr(indexer, "request_purge", lambda *args: queued.append(args) or True)
    with tenant_scope(1), get_db() as db:
        db.add(User(id=808, username="purge-owner", password="hash", tenant_id=1, is_active=True))
        expected = []
        for i, (device, status, active, residual) in enumerate((
            ("local-device", "purge_pending", False, False),
            ("local-device", "revoked", False, True),
            ("other-device", "purge_error", False, True),
            ("", "purge_pending", False, True),
            ("local-device", "revoked", False, False),
            ("local-device", "ready", True, True),
        )):
            grant = LocalFileGrant(
                tenant_id=1, owner_user_id=808, device_id=device,
                root_path=str(tmp_path / str(i)), is_active=active, scan_status=status,
            )
            db.add(grant)
            db.flush()
            if residual:
                db.add(LocalFileDocument(
                    tenant_id=1, grant_id=grant.id, owner_user_id=808,
                    path=str(tmp_path / str(i) / "a"), document_id="a",
                ))
            if i < 2:
                expected.append((grant.id, 808, 1))
        db.commit()
    result = indexer.schedule_local_file_observations()
    assert queued == expected
    assert result["purge_queued"] == 2


def test_revoked_purge_checks_document_grant_before_deleting(tmp_path, monkeypatch):
    from app.application.dataset_rag_app_service import DatasetRagApplicationService
    from app.db.models.local_file import LocalFileDocument
    from app.db.session import get_db

    storage = {
        "storage_path": tmp_path / "dataset.json",
        "embedder": lambda _text: [1.0],
        "rebuild_workers_enabled": False,
        "vector_index_backend_name": "none",
    }
    dataset = DatasetRagApplicationService(**storage)
    monkeypatch.setattr(
        "app.application.dataset_rag_app_service.get_dataset_rag_app_service", lambda: dataset
    )
    monkeypatch.setattr(indexer, "request_purge", lambda *_args: True)
    monkeypatch.setattr(indexer, "_on_current_device", lambda _grant: True)
    with tenant_scope(1):
        grant_id = service.create_grant(
            owner_id=7, tenant=1, mode="folder", root_path=str(tmp_path)
        )["id"]
        access = indexer._access_context(7, 1)
        ids = []
        for document_grant in (grant_id, grant_id + 1):
            result = dataset.ingest_document(
                dataset_id=indexer.DATASET_ID, source=f"{document_grant}.txt",
                text=f"document for grant {document_grant}", tenant_id="1",
                metadata={"local_file": True, "grant_id": document_grant}, access_context=access,
            )
            assert result["success"]
            document_id = result["document"]["document_id"]
            ids.append(document_id)
            with get_db() as db:
                db.add(LocalFileDocument(
                    tenant_id=1, owner_user_id=7, grant_id=grant_id,
                    path=str(tmp_path / f"{document_grant}.txt"), document_id=document_id,
                ))
                db.commit()
        service.revoke_grant(owner_id=7, tenant=1, grant_id=grant_id)
        indexer._purge_grant(grant_id, 7, 1)
        status = indexer.status_snapshot(grant_id, 7, 1)
        assert (status["scan_status"], status["total_documents"]) == ("purge_error", 1)
        reopened = DatasetRagApplicationService(**storage)
        original = reopened.delete_document(indexer.DATASET_ID, ids[0], access_context=access)
        assert original["error_code"] == "dataset_document_not_found"
        other = reopened.delete_document(
            indexer.DATASET_ID, ids[1],
            expected_metadata={"grant_id": grant_id + 1}, access_context=access,
        )
        assert other["success"]


def test_revoked_file_source_is_hidden_while_cleanup_is_pending(tmp_path, monkeypatch):
    from app.application.dataset_rag_app_service import (
        DATASET_READ_PERMISSION, DatasetAccessContext, DatasetRagApplicationService,
    )

    storage = dict(storage_path=tmp_path / "dataset.json", embedder=lambda _: [1.0],
                   rebuild_workers_enabled=False, vector_index_backend_name="none")
    dataset = DatasetRagApplicationService(**storage)
    monkeypatch.setattr("app.application.dataset_rag_app_service.get_dataset_rag_app_service",
                        lambda: dataset)
    monkeypatch.setattr(indexer, "request_purge", lambda *_: True)
    monkeypatch.setattr(indexer, "_on_current_device", lambda _: True)
    with tenant_scope(1):
        root = tmp_path / "documents"
        root.mkdir()
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(root))
        source = _write(root / "manual.txt", "sample text for local search")
        indexer._sync_grant(grant["id"], 7, 1)
        document = indexer._existing_document(grant["id"], 7, 1, str(source.resolve()))
        read = DatasetAccessContext(actor_id="7", tenant_id="1",
                                    permissions=frozenset({DATASET_READ_PERMISSION}))

        def preview(rag, document_id):
            return rag.document_chunks(indexer.DATASET_ID, document_id, access_context=read)

        assert preview(dataset, document.document_id)["total"] > 0
        separate = dataset.ingest_document(
            dataset_id=indexer.DATASET_ID, source="independent.txt", text="independent sample",
            tenant_id="1", access_context=indexer._access_context(7, 1),
        )
        independent = separate["document"]["document_id"]
        service.revoke_grant(owner_id=7, tenant=1, grant_id=grant["id"])
        with pytest.raises(service.LocalFileAccessError, match="清理"):
            service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(root))

        reopened = DatasetRagApplicationService(**storage)
        assert preview(reopened, document.document_id)["total"] == 0
        assert preview(reopened, independent)["total"] > 0
        exported = reopened.export_dataset(indexer.DATASET_ID, access_context=read)
        assert exported["success"]
        assert [row["document_id"] for row in exported["documents"]] == [independent]
        assert {row["metadata"]["document_id"] for row in exported["chunks"]} == {independent}
        for mode in ("keyword", "vector", "hybrid"):
            result = reopened.query(
                dataset_id=indexer.DATASET_ID, query="sample", retrieval_mode=mode, access_context=read,
            )
            assert result["success"]
            hits = {item["metadata"]["document_id"] for item in result["chunks"]}
            assert independent in hits and document.document_id not in hits
        status = reopened.status(indexer.DATASET_ID, access_context=read)
        assert [item["document_id"] for item in status["documents"]] == [independent]

        monkeypatch.setattr("app.application.dataset_rag_app_service.get_dataset_rag_app_service",
                            lambda: reopened)
        indexer._purge_grant(grant["id"], 7, 1)
        assert indexer.status_snapshot(grant["id"], 7, 1)["scan_status"] == "revoked"
        assert service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(root))["is_active"]
        assert source.is_file()
        assert preview(DatasetRagApplicationService(**storage), independent)["total"] > 0

        # A write-authorized full cleanup must still enumerate withdrawn documents.
        indexer._sync_grant(grant["id"], 7, 1)
        service.revoke_grant(owner_id=7, tenant=1, grant_id=grant["id"])
        cleared = reopened.clear_dataset(
            indexer.DATASET_ID, tenant_id="1", access_context=indexer._access_context(7, 1),
        )
        assert cleared["success"] and cleared["deleted_documents"] == 2


@pytest.mark.parametrize("ownership", ["original", "other_grant", "unknown", "other_tenant"])
def test_revoked_purge_reconciles_only_proven_orphan_chunks(tmp_path, monkeypatch, ownership):
    import json
    from app.application.dataset_rag_app_service import (
        DATASET_READ_PERMISSION, DatasetAccessContext, DatasetRagApplicationService,
    )

    storage = dict(storage_path=tmp_path / "dataset.json", embedder=lambda _: [1.0],
                   rebuild_workers_enabled=False, vector_index_backend_name="none")
    dataset = DatasetRagApplicationService(**storage)
    monkeypatch.setattr("app.application.dataset_rag_app_service.get_dataset_rag_app_service",
                        lambda: dataset)
    monkeypatch.setattr(indexer, "request_purge", lambda *_: True)
    monkeypatch.setattr(indexer, "_on_current_device", lambda _: True)
    root = tmp_path / "docs"
    root.mkdir()
    with tenant_scope(1):
        grant = service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(root))
        source = _write(root / "one.txt", "first source")
        _write(root / "two.txt", "second source")
        indexer._sync_grant(grant["id"], 7, 1)
        doc = indexer._existing_document(grant["id"], 7, 1, str(source.resolve()))
        service.revoke_grant(owner_id=7, tenant=1, grant_id=grant["id"])

        # Historical snapshots can contain worksheet chunks without a manifest.
        path = storage["storage_path"]
        raw = json.loads(path.read_text())
        state = raw["datasets"][indexer.DATASET_ID]
        del state["documents"][doc.document_id]
        for chunk in state["chunks"]:
            metadata = chunk["metadata"]
            if metadata["document_id"] != doc.document_id:
                continue
            if ownership == "other_grant":
                metadata["grant_id"] += 1
            elif ownership == "unknown":
                metadata.pop("grant_id")
                metadata.pop("local_file")
            elif ownership == "other_tenant":
                metadata["tenant_id"] = "2"
        path.write_text(json.dumps(raw))
        dataset = DatasetRagApplicationService(**storage)
        read = DatasetAccessContext(actor_id="7", tenant_id="1",
                                    permissions=frozenset({DATASET_READ_PERMISSION}))
        result = dataset.query(dataset_id=indexer.DATASET_ID, query="first source",
                               retrieval_mode="keyword", access_context=read)
        assert result["success"] and not result["chunks"]
        exported = dataset.export_dataset(indexer.DATASET_ID, access_context=read)
        assert exported["success"] and not exported["chunks"] and not exported["documents"]
        indexer._purge_grant(grant["id"], 7, 1)
        status = indexer.status_snapshot(grant["id"], 7, 1)
        remaining = json.loads(path.read_text())["datasets"][indexer.DATASET_ID]["chunks"]
        if ownership == "original":
            assert status["scan_status"] == "revoked" and not remaining
        else:
            assert status["scan_status"] == "purge_error" and status["total_documents"] == 1
            assert remaining and all(c["metadata"]["document_id"] == doc.document_id for c in remaining)
            with pytest.raises(service.LocalFileAccessError, match="清理"):
                service.create_grant(owner_id=7, tenant=1, mode="folder", root_path=str(root))
        assert source.is_file()
