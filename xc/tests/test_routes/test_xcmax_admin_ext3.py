"""Sync changes, conflicts, pushes, cursors and stream delivery."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

import app.fastapi_routes.xcmax_admin as admin_routes
from tests.fixtures.xcmax_admin_routes import client as client


class TestSyncStreamRoute:
    """Cover the sync_stream StreamingResponse."""

    def test_returns_streaming_response(self, client: TestClient, sync_stream_request):
        """Line 1827: returns StreamingResponse.

        The underlying _sync_sse_generator loops forever waiting for
        request.is_disconnected(); to keep the test finite we patch the
        generator to yield a single event and stop.
        """

        async def _finite_gen(request, since_cursor):
            yield 'data: {"type":"connected","cursor":0}\n\n'

        with patch(
            "app.fastapi_routes.xcmax_admin._sync_sse_generator",
            new=_finite_gen,
        ):
            resp = client.get("/api/xcmax/sync/stream?since_cursor=0")
        assert resp.status_code == 200
        assert "text/event-stream" in resp.headers.get("content-type", "")


class TestSyncEndpoints:
    @pytest.mark.parametrize("sent,failed,total", [(0, 1, 3), (1, 1, 3), (1, 0, 2)])
    def test_incomplete_push_preserves_batch_counts(self, client, sent, failed, total):
        counts = {"sent": sent, "failed": failed, "total_pending": total}
        with patch("app.application.xcmax_sync_app.push_outbox", return_value=counts):
            response = client.post("/api/xcmax/sync/push")
        assert response.json() == {"success": False, "message": "本批同步推送未完成", "data": counts}

    @pytest.mark.parametrize("counts", [{}, {"sent": True, "failed": 0, "total_pending": 1}])
    def test_invalid_push_receipt(self, client, counts):
        with patch("app.application.xcmax_sync_app.push_outbox", return_value=counts):
            response = client.post("/api/xcmax/sync/push")
        assert response.status_code == 502
        assert response.json()["success"] is False

    def test_admin_sync_requires_configured_peer(self, client, monkeypatch):
        monkeypatch.delenv("XCMAX_REMOTE_HOST", raising=False)
        with patch("app.db.xcmax_sync.SyncDb") as store:
            for action in ("push", "pull"):
                response = client.post(f"/api/xcmax/sync/{action}")
                assert response.json()["success"] is False
            store.assert_not_called()

    @pytest.mark.parametrize(
        "host,acknowledge", [("", False), ("peer.test", False), ("peer.test", True)]
    )
    def test_entitlement_receipt_matches_the_queued_change(
        self, client, tmp_path, monkeypatch, host, acknowledge
    ):
        from app.db import xcmax_sync
        from app.domain.shared_services import xcmax_sync_service

        monkeypatch.setattr(xcmax_sync, "_db_path", tmp_path / "sync.db")
        monkeypatch.setenv("XCMAX_REMOTE_HOST", host)
        monkeypatch.setattr(admin_routes, "_require_market_admin_session", lambda req: None)
        store = xcmax_sync.SyncDb()
        xcmax_sync_service.record_change("ecosystem", "unrelated", "sync", {})

        def push(*, remote_host, remote_port):
            assert remote_host == host
            xcmax_sync_service._peer_base_url(remote_host, remote_port)
            items = store.get_pending_outbox()
            store.mark_outbox_sent(items[0]["id"])
            if acknowledge:
                store.mark_outbox_sent(items[1]["id"])
            count = 2 if acknowledge else 1
            return {"sent": count, "failed": 0, "total_pending": count}

        with (
            patch("app.application.xcmax_sync_app.push_outbox", side_effect=push),
            patch("app.application.session_account_meta.audit_admin_action") as audit,
        ):
            response = client.post(
                "/api/xcmax/admin/market/users/10/entitlements/push", json={"username": "test-user"}
            )
        body = response.json()
        assert response.status_code == (200 if acknowledge else 502)
        assert body["success"] is acknowledge
        assert store.outbox_change_was_sent(body["data"]["change_id"]) is acknowledge
        assert audit.called is acknowledge

    @pytest.mark.asyncio
    async def test_sync_receive_list_body(self):
        """Lines 1696: body is a list → items = body directly.

        Calls the function directly because FastAPI can't parse dict|list
        via TestClient in this version.
        """
        mock_db = MagicMock()
        mock_db.enqueue_inbox.return_value = 2
        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch("app.application.xcmax_sync_app.apply_inbox", return_value={"applied": 2}),
            patch("app.mod_sdk.audit.write_audit_event"),
        ):
            result = await admin_routes.sync_receive(
                [{"entity": "product", "id": 1}, {"entity": "product", "id": 2}]
            )
        assert result["success"] is True
        assert result["received"] == 2

    @pytest.mark.asyncio
    async def test_sync_receive_dict_body(self):
        """Lines 1696: body is a dict → wrapped in list."""
        mock_db = MagicMock()
        mock_db.enqueue_inbox.return_value = 1
        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch("app.application.xcmax_sync_app.apply_inbox", return_value={"applied": 1}),
            patch("app.mod_sdk.audit.write_audit_event"),
        ):
            result = await admin_routes.sync_receive({"entity": "product", "id": 1})
        assert result["success"] is True
        assert result["received"] == 1

    @pytest.mark.asyncio
    async def test_sync_receive_apply_error_handled(self):
        """Lines 1702-1703: apply_inbox raises → result includes error key."""
        mock_db = MagicMock()
        mock_db.enqueue_inbox.return_value = 1
        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch(
                "app.application.xcmax_sync_app.apply_inbox",
                side_effect=ConnectionError("sync store unavailable"),
            ),
            patch("app.mod_sdk.audit.write_audit_event"),
        ):
            result = await admin_routes.sync_receive({"entity": "x"})
        assert result["success"] is True
        assert "apply_result" in result


class TestSyncSseGenerator:
    @pytest.mark.asyncio
    async def test_generator_with_changes(self, sync_stream_request):
        req = sync_stream_request()
        req.is_disconnected = AsyncMock(return_value=False)

        mock_db = MagicMock()
        rows = [{"id": 1, "entity_type": "im_message"}]
        mock_db.get_status.return_value = {"healthy": True}

        # Generator yields connected event, then changes, then we break by disconnecting
        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch(
                "app.domain.shared_services.xcmax_sync_service.mobile_im_events",
                return_value=(rows, 1),
            ),
        ):
            gen = admin_routes._sync_sse_generator(req, since_cursor=0)
            # Consume first event (connected)
            first = await gen.__anext__()
            assert "connected" in first
            # Consume second event (changes)
            second = await gen.__anext__()
            assert "cursor" in second
            # Now disconnect
            req.is_disconnected = AsyncMock(return_value=True)
            # Should stop on next iteration
            with pytest.raises(StopAsyncIteration):
                await gen.__anext__()

    @pytest.mark.asyncio
    async def test_generator_with_heartbeat(self, sync_stream_request):
        req = sync_stream_request(status_only=True)
        req.is_disconnected = AsyncMock(return_value=False)

        mock_db = MagicMock()
        mock_db.get_status.return_value = {"healthy": True}

        with patch("app.db.xcmax_sync.SyncDb", return_value=mock_db):
            gen = admin_routes._sync_sse_generator(req, since_cursor=0)
            first = await gen.__anext__()
            assert "connected" in first
            second = await gen.__anext__()
            assert "heartbeat" in second
            req.is_disconnected = AsyncMock(return_value=True)
            with pytest.raises(StopAsyncIteration):
                await gen.__anext__()

    @pytest.mark.asyncio
    async def test_generator_with_error(self, sync_stream_request):
        req = sync_stream_request()
        req.is_disconnected = AsyncMock(return_value=False)

        with (
            patch(
                "app.db.xcmax_sync.SyncDb",
                side_effect=RuntimeError("db error"),
            ),
            patch(
                "app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS",
                (RuntimeError,),
            ),
        ):
            gen = admin_routes._sync_sse_generator(req, since_cursor=0)
            first = await gen.__anext__()
            assert "connected" in first
            second = await gen.__anext__()
            assert "error" in second
            req.is_disconnected = AsyncMock(return_value=True)
            with pytest.raises(StopAsyncIteration):
                await gen.__anext__()


class TestSyncReceiveAdditional:
    @pytest.mark.asyncio
    async def test_sync_receive_apply_error(self):
        mock_db = MagicMock()
        mock_db.enqueue_inbox.return_value = 1
        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch(
                "app.application.xcmax_sync_app.apply_inbox",
                side_effect=RuntimeError("apply fail"),
            ),
            patch(
                "app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS",
                (RuntimeError,),
            ),
            patch("app.mod_sdk.audit.write_audit_event"),
        ):
            result = await admin_routes.sync_receive({"entity_type": "product"})
        assert result["success"] is True
        assert result["received"] == 1
        assert "error" in result["apply_result"]

    @pytest.mark.asyncio
    async def test_sync_receive_audit_error(self):
        mock_db = MagicMock()
        mock_db.enqueue_inbox.return_value = 1
        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch(
                "app.application.xcmax_sync_app.apply_inbox",
                return_value={"applied": 1},
            ),
            patch(
                "app.mod_sdk.audit.write_audit_event",
                side_effect=RuntimeError("audit fail"),
            ),
            patch(
                "app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS",
                (RuntimeError,),
            ),
        ):
            result = await admin_routes.sync_receive({"entity_type": "product"})
        assert result["success"] is True

    @pytest.mark.asyncio
    async def test_sync_receive_db_error(self):
        with (
            patch(
                "app.db.xcmax_sync.SyncDb",
                side_effect=RuntimeError("db init fail"),
            ),
            patch(
                "app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS",
                (RuntimeError,),
            ),
        ):
            result = await admin_routes.sync_receive({"entity_type": "product"})
        assert isinstance(result, JSONResponse)
        assert result.status_code == 500


class TestResolveConflictAdditional:
    @pytest.mark.usefixtures("sync_admin_session")
    def test_resolution_store_failure_returns_500(self, client):
        with patch("app.db.xcmax_sync.SyncDb", side_effect=OSError("store unavailable")):
            response = client.post("/api/xcmax/sync/conflicts/1/resolve", json={"action": "skip"})
        assert response.status_code == 500


class TestSyncStatus:
    """Cover sync_status route."""

    @pytest.mark.asyncio
    async def test_success(self, client: TestClient):
        mock_db = MagicMock()
        mock_db.get_status.return_value = {"healthy": True, "outbox_count": 0}
        with patch("app.db.xcmax_sync.SyncDb", return_value=mock_db):
            response = client.get("/api/xcmax/sync/status")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["data"]["healthy"] is True

    @pytest.mark.asyncio
    async def test_db_error_returns_fallback(self, client: TestClient):
        with (
            patch(
                "app.db.xcmax_sync.SyncDb",
                side_effect=RuntimeError("db init fail"),
            ),
            patch("app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS", (RuntimeError,)),
        ):
            response = client.get("/api/xcmax/sync/status")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["data"]["healthy"] is False
        assert "note" in data["data"]


class TestSyncPush:
    """Cover sync_push route."""

    @pytest.mark.asyncio
    async def test_success(self, client: TestClient):
        with patch(
            "app.application.xcmax_sync_app.push_outbox",
            return_value={"sent": 5, "failed": 0, "total_pending": 5},
        ):
            response = client.post("/api/xcmax/sync/push")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["data"]["sent"] == 5

    @pytest.mark.asyncio
    async def test_error_returns_500(self, client: TestClient):
        with (
            patch(
                "app.application.xcmax_sync_app.push_outbox",
                side_effect=RuntimeError("push fail"),
            ),
            patch("app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS", (RuntimeError,)),
        ):
            response = client.post("/api/xcmax/sync/push")
        assert response.status_code == 500
        data = response.json()
        assert data["success"] is False
        assert "推送失败" in data["message"]


class TestSyncChanges:
    """Cover sync_changes route."""

    @pytest.mark.asyncio
    async def test_success(self, client: TestClient):
        mock_db = MagicMock()
        mock_db.get_changes.return_value = [{"id": 1, "entity_type": "product"}]
        with patch("app.db.xcmax_sync.SyncDb", return_value=mock_db):
            response = client.get("/api/xcmax/sync/changes?since_cursor=0&limit=10")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["count"] == 1

    @pytest.mark.asyncio
    async def test_db_error_returns_unavailable(self, client: TestClient):
        with (
            patch(
                "app.db.xcmax_sync.SyncDb",
                side_effect=RuntimeError("db fail"),
            ),
            patch("app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS", (RuntimeError,)),
        ):
            response = client.get("/api/xcmax/sync/changes")
        assert response.status_code == 503
        assert response.json() == {"success": False, "message": "同步变更暂时无法读取"}
        assert "db fail" not in response.text


class TestSyncPull:
    """Cover sync_pull route."""

    @pytest.mark.asyncio
    async def test_success(self, client: TestClient):
        with (
            patch(
                "app.application.xcmax_sync_app.pull_from_remote",
                return_value={"pulled": 3},
            ),
            patch(
                "app.application.xcmax_sync_app.apply_inbox",
                return_value={"applied": 3, "errors": 0, "conflicts": 0},
            ),
        ):
            response = client.post("/api/xcmax/sync/pull")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["data"]["pull"]["pulled"] == 3
        assert data["data"]["apply"]["applied"] == 3

    @pytest.mark.asyncio
    async def test_error_returns_500(self, client: TestClient):
        with (
            patch(
                "app.application.xcmax_sync_app.pull_from_remote",
                side_effect=RuntimeError("pull fail"),
            ),
            patch("app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS", (RuntimeError,)),
        ):
            response = client.post("/api/xcmax/sync/pull")
        assert response.status_code == 500
        data = response.json()
        assert data["success"] is False


class TestListConflicts:
    """Cover list_conflicts route."""

    @pytest.mark.usefixtures("sync_admin_session")
    @pytest.mark.asyncio
    async def test_success(self, client: TestClient):
        with patch(
            "app.db.xcmax_sync.SyncDb.list_conflicts",
            return_value=[{"id": 1, "entity_type": "product"}],
        ):
            response = client.get("/api/xcmax/sync/conflicts")
        assert response.status_code == 200
        data = response.json()
        assert data["success"] is True
        assert data["count"] == 1

    @pytest.mark.usefixtures("sync_admin_session")
    @pytest.mark.asyncio
    async def test_read_error_returns_unavailable(self, client: TestClient):
        with (
            patch(
                "app.db.xcmax_sync.SyncDb.list_conflicts",
                side_effect=RuntimeError("conflict fail"),
            ),
            patch("app.fastapi_routes.xcmax_admin.RECOVERABLE_ERRORS", (RuntimeError,)),
        ):
            response = client.get("/api/xcmax/sync/conflicts")
        assert response.status_code == 503
        data = response.json()
        assert data["success"] is False
        assert "count" not in data
        assert data["message"]


class TestSyncReceiveDeep:
    """Deep coverage for sync_receive."""

    @pytest.mark.asyncio
    async def test_receive_list_body(self):
        """sync_receive with list body should process each item."""
        mock_db = MagicMock()
        mock_db.enqueue_inbox.return_value = 2
        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch(
                "app.application.xcmax_sync_app.apply_inbox",
                return_value={"applied": 2},
            ),
            patch("app.mod_sdk.audit.write_audit_event"),
        ):
            result = await admin_routes.sync_receive(
                [{"entity_type": "product"}, {"entity_type": "order"}]
            )
        assert result["success"] is True
        assert result["received"] == 2

    @pytest.mark.asyncio
    async def test_receive_dict_body(self):
        """sync_receive with dict body should wrap in list."""
        mock_db = MagicMock()
        mock_db.enqueue_inbox.return_value = 1
        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch(
                "app.application.xcmax_sync_app.apply_inbox",
                return_value={"applied": 1},
            ),
            patch("app.mod_sdk.audit.write_audit_event"),
        ):
            result = await admin_routes.sync_receive({"entity_type": "product"})
        assert result["success"] is True
        assert result["received"] == 1


class TestSyncSseGeneratorDeep:
    """Deep coverage for _sync_sse_generator."""

    @pytest.mark.asyncio
    async def test_connected_event_first(self, sync_stream_request):
        """First event should be connected event."""
        req = sync_stream_request()
        req.is_disconnected = AsyncMock(return_value=True)  # Disconnect immediately

        gen = admin_routes._sync_sse_generator(req, since_cursor=42)
        first = await gen.__anext__()
        assert "connected" in first
        assert "42" in first  # cursor should be in event

    @pytest.mark.asyncio
    async def test_changes_update_cursor(self, sync_stream_request):
        """Changes should update the cursor."""
        req = sync_stream_request()
        req.is_disconnected = AsyncMock(return_value=False)

        mock_db = MagicMock()
        rows = [{"id": 100, "entity_type": "im_message"}]
        mock_db.get_status.return_value = {"healthy": True}

        with (
            patch("app.db.xcmax_sync.SyncDb", return_value=mock_db),
            patch(
                "app.domain.shared_services.xcmax_sync_service.mobile_im_events",
                return_value=(rows, 100),
            ),
        ):
            gen = admin_routes._sync_sse_generator(req, since_cursor=0)
            first = await gen.__anext__()  # connected
            second = await gen.__anext__()  # changes
            assert "100" in second  # new cursor
            req.is_disconnected = AsyncMock(return_value=True)
            with pytest.raises(StopAsyncIteration):
                await gen.__anext__()
