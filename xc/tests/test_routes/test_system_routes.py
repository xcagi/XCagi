"""Tests for app.fastapi_routes.domains.system.routes — system/performance/template routes with mocked dependencies."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes.domains.system import routes
from app.fastapi_routes.tools_execute import router as tools_execute_router
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def _assert_pending(response):
    assert response.status_code == 202, response.text
    receipt = response.json()
    assert receipt["success"] is False
    assert receipt["execution_state"] == "waiting_approval", receipt
    assert receipt["pending_approval"] is True
    assert receipt["run_id"] == receipt["agent_run_id"]
    assert receipt["task_id"] and receipt["approval_request_id"]
    assert receipt.get("outcome") != "unknown"


def _assert_shared_error_0(self, client, _shared_literal_0, _shared_literal_1):
    with patch(_shared_literal_0, side_effect=RuntimeError("fail")):
        r = client.get(_shared_literal_1)
        assert r.status_code == 500


def _assert_shared_healthy_1(self, client, _shared_literal_0, _shared_literal_1):
    mock_opt = MagicMock()
    mock_opt.get_health_check.return_value = {
        "status": _shared_literal_0,
        "timestamp": 0,
        "checks": {},
    }
    with patch(
        "app.utils.performance.performance_initializer.get_performance_optimizer",
        return_value=mock_opt,
    ):
        r = client.get("/api/performance/health")
        assert r.status_code == _shared_literal_1


@pytest.fixture
def client(trusted_actor, local_tools, monkeypatch, tmp_path) -> TestClient:
    from app.application.agent_orchestrator import InMemoryAgentRunRepository

    repo = InMemoryAgentRunRepository()
    monkeypatch.setenv("XCAGI_TOOL_IDEMPOTENCY_PATH", str(tmp_path / "tool-idempotency.sqlite"))
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("XCAGI_DESKTOP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr(
        "app.application.agent_orchestrator.orchestrator.get_agent_run_repository",
        lambda: repo,
    )
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(tools_execute_router)
    return TestClient(
        app,
        raise_server_exceptions=False,
        headers={
            **trusted_actor(role="admin").headers,
            "Idempotency-Key": uuid.uuid4().hex,
        },
    )


# ---------------------------------------------------------------------------
# system_config_get
# ---------------------------------------------------------------------------


class TestSystemConfigGet:
    def test_returns_data(self, client: TestClient):
        r = client.get("/api/system/config")
        assert r.status_code == 200
        data = r.json()
        assert data["success"] is True
        assert "data" in data


# ---------------------------------------------------------------------------
# system_info_get
# ---------------------------------------------------------------------------


class TestSystemInfoGet:
    def test_success(self, client: TestClient):
        mock_svc = MagicMock()
        mock_svc.get_system_info.return_value = {"version": "10.0.0"}
        with patch(
            "app.application.facades.session_facade.get_system_service",
            return_value=mock_svc,
        ):
            r = client.get("/api/system/info")
            assert r.json()["success"] is True

    def test_error(self, client: TestClient):
        return _assert_shared_error_0(
            self,
            client,
            "app.application.facades.session_facade.get_system_service",
            "/api/system/info",
        )


# ---------------------------------------------------------------------------
# system_printer_get / system_printer_post
# ---------------------------------------------------------------------------


class TestSystemPrinter:
    def test_get_success(self, client: TestClient):
        mock_svc = MagicMock()
        mock_svc.get_printer_config.return_value = {"default": "HP"}
        with patch(
            "app.application.facades.session_facade.get_system_service",
            return_value=mock_svc,
        ):
            r = client.get("/api/system/printer")
            assert r.json()["success"] is True

    def test_get_error(self, client: TestClient):
        return _assert_shared_error_0(
            self,
            client,
            "app.application.facades.session_facade.get_system_service",
            "/api/system/printer",
        )

    def test_post_empty_body(self, client: TestClient):
        r = client.post("/api/system/printer", json={})
        assert r.status_code == 400

    def test_post_no_printer_name(self, client: TestClient):
        r = client.post("/api/system/printer", json={"other": "value"})
        assert r.status_code == 400

    def test_post_success(self, client: TestClient, local_tools):
        mock_svc = MagicMock()
        mock_svc.set_default_printer.return_value = {"success": True}
        with patch(
            "app.application.facades.session_facade.get_system_service",
            return_value=mock_svc,
        ):
            r = client.post("/api/system/printer", json={"printer_name": "HP"})
            _assert_pending(r)
        mock_svc.set_default_printer.assert_not_called()

    def test_post_fail(self, client: TestClient, local_tools):
        mock_svc = MagicMock()
        mock_svc.set_default_printer.return_value = {
            "success": False,
            "message": "error",
        }
        with patch(
            "app.application.facades.session_facade.get_system_service",
            return_value=mock_svc,
        ):
            r = client.post("/api/system/printer", json={"printer_name": "HP"})
            _assert_pending(r)


# ---------------------------------------------------------------------------
# system_startup_get / post / delete
# ---------------------------------------------------------------------------


class TestSystemStartup:
    def test_get_success(self, client: TestClient):
        mock_svc = MagicMock()
        mock_svc.get_startup_config.return_value = {"enabled": False}
        with patch(
            "app.application.facades.session_facade.get_system_service",
            return_value=mock_svc,
        ):
            r = client.get("/api/system/startup")
            assert r.json()["success"] is True

    def test_get_error(self, client: TestClient):
        return _assert_shared_error_0(
            self,
            client,
            "app.application.facades.session_facade.get_system_service",
            "/api/system/startup",
        )

    def test_post_success(self, client: TestClient, local_tools):
        mock_svc = MagicMock()
        mock_svc.enable_startup.return_value = {"success": True}
        with patch(
            "app.application.facades.session_facade.get_system_service",
            return_value=mock_svc,
        ):
            r = client.post("/api/system/startup")
            _assert_pending(r)
        mock_svc.enable_startup.assert_not_called()

    def test_delete_success(self, client: TestClient, local_tools):
        mock_svc = MagicMock()
        mock_svc.disable_startup.return_value = {"success": True}
        with patch(
            "app.application.facades.session_facade.get_system_service",
            return_value=mock_svc,
        ):
            r = client.delete("/api/system/startup")
            _assert_pending(r)
        mock_svc.disable_startup.assert_not_called()

    def test_delete_error(self, client: TestClient):
        with patch(
            "app.application.facades.session_facade.get_system_service",
            side_effect=RuntimeError("fail"),
        ):
            r = client.delete("/api/system/startup")
            _assert_pending(r)


# ---------------------------------------------------------------------------
# database backups
# ---------------------------------------------------------------------------


class TestDatabaseBackups:
    def test_list_success(self, client: TestClient):
        mock_svc = MagicMock()
        mock_svc.list_backups.return_value = {"success": True, "data": []}
        with patch(
            "app.application.facades.session_facade.get_database_service",
            return_value=mock_svc,
        ):
            r = client.get("/api/database/backups")
            assert r.json()["success"] is True

    def test_list_error(self, client: TestClient):
        return _assert_shared_error_0(
            self,
            client,
            "app.application.facades.session_facade.get_database_service",
            "/api/database/backups",
        )

    def test_backup_success(self, client: TestClient):
        mock_svc = MagicMock()
        mock_svc.backup_database.return_value = {"success": True}
        with patch(
            "app.application.facades.session_facade.get_database_service",
            return_value=mock_svc,
        ):
            r = client.post("/api/database/backup")
            _assert_pending(r)
        mock_svc.backup_database.assert_not_called()

    def test_backup_error(self, client: TestClient, local_tools):
        with patch(
            "app.application.facades.session_facade.get_database_service",
            side_effect=RuntimeError("fail"),
        ):
            r = client.post("/api/database/backup")
            _assert_pending(r)

    @pytest.mark.parametrize("action", ["delete", "restore"])
    def test_destructive_backup_action_requires_approval(self, client: TestClient, action):
        service = MagicMock()
        with patch(
            "app.application.facades.session_facade.get_database_service",
            return_value=service,
        ):
            response = (
                client.delete("/api/database/backup/test.sql")
                if action == "delete"
                else client.post("/api/database/restore", json={"backup_file": "backup.sql"})
            )
        assert response.status_code == 202
        assert response.json()["error_code"] == "approval_required"
        service.delete_backup.assert_not_called()
        service.restore_database.assert_not_called()

    def test_restore_missing_file(self, client: TestClient):
        r = client.post("/api/database/restore", json={})
        assert r.status_code == 400


# ---------------------------------------------------------------------------
# performance routes
# ---------------------------------------------------------------------------


class TestPerformanceStatus:
    def test_not_initialized(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt._initialized = False
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/status")
            assert r.status_code == 503

    def test_initialized(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt._initialized = True
        mock_opt.get_status.return_value = {"status": "ok"}
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/status")
            assert r.json()["success"] is True

    def test_error(self, client: TestClient):
        return _assert_shared_error_0(
            self,
            client,
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            "/api/performance/status",
        )


class TestPerformanceHealth:
    def test_healthy(self, client: TestClient):
        return _assert_shared_healthy_1(self, client, "healthy", 200)

    def test_degraded(self, client: TestClient):
        return _assert_shared_healthy_1(self, client, "degraded", 503)

    def test_unhealthy(self, client: TestClient):
        return _assert_shared_healthy_1(self, client, "unhealthy", 500)

    def test_with_issues(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.get_health_check.return_value = {
            "status": "healthy",
            "timestamp": 0,
            "checks": {},
            "issues": ["slow"],
        }
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/health")
            assert r.json()["issues"] == ["slow"]

    def test_error(self, client: TestClient):
        return _assert_shared_error_0(
            self,
            client,
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            "/api/performance/health",
        )


class TestPerformanceMetricsSummary:
    def test_no_monitor(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.performance_monitor = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/metrics/summary")
            assert r.status_code == 503

    def test_success(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.performance_monitor.get_metrics_summary.return_value = {"avg_ms": 100}
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/metrics/summary")
            assert r.json()["success"] is True


class TestPerformanceMetricsPrometheus:
    def test_no_monitor(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.performance_monitor = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/metrics/prometheus")
            assert r.status_code == 503

    def test_success(self, client: TestClient):
        mock_opt = MagicMock()
        from prometheus_client.parser import text_string_to_metric_families

        from app.utils.performance.performance_monitor import PerformanceMonitor

        mock_opt.performance_monitor = PerformanceMonitor()
        mock_opt.performance_monitor.record_metric("read", 100)
        mock_opt.performance_monitor.record_metric("read", 200)
        mock_opt.performance_monitor.record_api_call("/a/b", "GET", 200, 1)
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/metrics/prometheus")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/plain")
        samples = [
            (sample.name, sample.labels, sample.value)
            for family in text_string_to_metric_families(r.text)
            for sample in family.samples
        ]
        assert samples == [
            ("xcagi_request_duration_seconds_count", {"name": "read", "success": "true"}, 2),
            ("xcagi_request_duration_seconds_sum", {"name": "read", "success": "true"}, pytest.approx(0.3)),
            ("xcagi_api_requests_total", {"method": "GET", "endpoint": "/a/b"}, 1),
        ]


class TestPerformanceCacheStats:
    def test_no_redis(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.redis_cache = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/cache/stats")
            assert r.status_code == 503

    def test_success(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.redis_cache.stats = {"hits": 100}
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/cache/stats")
            assert r.json()["success"] is True


class TestPerformanceCacheClear:
    def test_no_redis(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.redis_cache = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.post("/api/performance/cache/clear")
            _assert_pending(r)

    def test_clear_with_pattern(self, client: TestClient, local_tools):
        mock_opt = MagicMock()
        mock_opt.redis_cache.clear_pattern.return_value = 5
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.post("/api/performance/cache/clear?pattern=test:*")
            _assert_pending(r)
        mock_opt.redis_cache.clear_pattern.assert_not_called()

    def test_clear_local(self, client: TestClient, local_tools):
        mock_opt = MagicMock()
        mock_opt.redis_cache.clear_local_cache = MagicMock()
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.post("/api/performance/cache/clear")
            _assert_pending(r)
        mock_opt.redis_cache.clear_local_cache.assert_not_called()


class TestPerformanceCacheInvalidate:
    def test_empty_keys(self, client: TestClient):
        r = client.post("/api/performance/cache/invalidate", json={"keys": []})
        assert r.status_code == 400

    def test_no_redis(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.redis_cache = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.post("/api/performance/cache/invalidate", json={"keys": ["k1"]})
            _assert_pending(r)

    def test_success(self, client: TestClient, local_tools):
        mock_opt = MagicMock()
        mock_opt.redis_cache.delete.return_value = 1
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.post("/api/performance/cache/invalidate", json={"keys": ["k1"]})
            _assert_pending(r)
        mock_opt.redis_cache.delete.assert_not_called()


class TestPerformanceTasksStatus:
    def test_no_task_manager(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.async_task_manager = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/tasks/status")
            assert r.status_code == 503

    def test_task_not_found(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.async_task_manager.get_status.return_value = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/tasks/status?task_id=bad")
            assert r.status_code == 404

    def test_task_found(self, client: TestClient):
        mock_result = MagicMock()
        mock_result.task_id = "t1"
        mock_result.status.value = "running"
        mock_result.progress = 0.5
        mock_result.duration_ms = 100.0
        mock_result.error = None
        mock_result.metadata = {"task_name": "test"}
        mock_opt = MagicMock()
        mock_opt.async_task_manager.get_status.return_value = mock_result
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/tasks/status?task_id=t1")
            assert r.json()["success"] is True

    def test_all_tasks(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.async_task_manager.active_tasks = {}
        mock_opt.async_task_manager.stats = {"total": 0}
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/tasks/status")
            assert r.json()["success"] is True


class TestPerformanceAlerts:
    def test_no_monitor(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.performance_monitor = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/alerts")
            assert r.status_code == 503

    def test_success(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.performance_monitor.get_alerts.return_value = []
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/alerts")
            assert r.json()["success"] is True


class TestPerformanceSlowQueries:
    def test_no_optimizer(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.query_optimizer = None
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/slow-queries")
            assert r.status_code == 503

    def test_success(self, client: TestClient):
        mock_opt = MagicMock()
        mock_opt.query_optimizer.get_slow_queries.return_value = []
        with patch(
            "app.utils.performance.performance_initializer.get_performance_optimizer",
            return_value=mock_opt,
        ):
            r = client.get("/api/performance/slow-queries")
            assert r.json()["success"] is True


class TestPerformanceOptimizeReinitialize:
    def test_reinitialize_requires_approval(self, client: TestClient):
        with patch(
            "app.utils.performance.performance_initializer.init_performance_optimization"
        ) as init:
            response = client.post("/api/performance/optimize/reinitialize")
        assert response.status_code == 202
        assert response.json()["error_code"] == "approval_required"
        init.assert_not_called()


# ---------------------------------------------------------------------------
# templates routes
# ---------------------------------------------------------------------------


class TestTemplatesProgress:
    def test_success(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.system.system_routes.get_template_analysis_progress",
            return_value={
                "progress": 50,
                "success": True,
                "task_id": "task1",
                "step": 1,
                "message": "done",
                "completed": False,
            },
        ):
            r = client.get("/api/templates/progress/task1")
            assert r.json()["progress"] == 50


class TestTemplatesDelete:
    def test_missing_id(self, client: TestClient):
        r = client.request(
            "DELETE",
            "/api/templates/delete",
            content=json.dumps({}),
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 400, r.text

    def test_fs_template_empty_filename(self, client: TestClient):
        r = client.request(
            "DELETE",
            "/api/templates/delete",
            content=json.dumps({"id": "fs:"}),
            headers={"Content-Type": "application/json"},
        )
        _assert_pending(r)

    def test_fs_template_not_found(self, client: TestClient):
        with patch(
            "app.fastapi_routes.domains.system.system_routes.get_base_dir",
            return_value="/nonexistent",
        ):
            r = client.request(
                "DELETE",
                "/api/templates/delete",
                content=json.dumps({"id": "fs:missing.docx"}),
                headers={"Content-Type": "application/json"},
            )
            _assert_pending(r)

    def test_builtin_fs_template_is_refused_and_preserved(self, client: TestClient, tmp_path):
        test_file = tmp_path / "test.docx"
        test_file.write_text("content")
        with patch(
            "app.fastapi_routes.domains.system.system_routes.get_base_dir",
            return_value=str(tmp_path),
        ):
            r = client.request(
                "DELETE",
                "/api/templates/delete",
                content=json.dumps({"id": "fs:test.docx"}),
                headers={"Content-Type": "application/json"},
            )
            _assert_pending(r)
            assert r.json()["success"] is False
            assert test_file.read_text() == "content"

    def test_db_template_delete_waits_before_reading_or_mutating(self, client: TestClient):
        with patch("app.db.init_db.init_template_tables") as init_templates:
            r = client.request(
                "DELETE",
                "/api/templates/delete",
                content=json.dumps({"id": "db:9999"}),
                headers={"Content-Type": "application/json"},
            )
            _assert_pending(r)
            init_templates.assert_not_called()

    def test_unsupported_type(self, client: TestClient):
        r = client.request(
            "DELETE",
            "/api/templates/delete",
            content=json.dumps({"id": "other:123"}),
            headers={"Content-Type": "application/json"},
        )
        _assert_pending(r)

    def test_delete_handler_is_not_called_before_approval(self, client: TestClient):
        with patch(
            "app.application.document_template_operations.run_archive_template_delete",
            side_effect=RuntimeError("fail"),
        ) as delete:
            r = client.request(
                "DELETE",
                "/api/templates/delete",
                content=json.dumps({"id": "fs:test.docx"}),
                headers={"Content-Type": "application/json"},
            )
        assert r.status_code == 202, r.text
        assert r.json()["success"] is False and r.json()["approval_request_id"]
        delete.assert_not_called()


class TestTemplatesCreate:
    def test_success(self, client: TestClient, local_tools):
        with patch(
            "app.application.document_template_operations.run_archive_template_create",
            return_value=({"success": True}, 200),
        ):
            r = client.post("/api/templates/create", json={"name": "test"})
            _assert_pending(r)


class TestTemplatesUpdate:
    def test_success(self, client: TestClient, local_tools):
        with patch(
            "app.application.document_template_operations.run_archive_template_update",
            return_value=({"success": True}, 200),
        ):
            r = client.post("/api/templates/update", json={"id": 1, "name": "updated"})
            _assert_pending(r)


class TestTemplatesDeletePost:
    def test_delegates_to_delete(self, client: TestClient):
        with patch("app.utils.path_io.path_utils.get_base_dir", return_value="/nonexistent"):
            r = client.post("/api/templates/delete", json={"id": "fs:missing.docx"})
            _assert_pending(r)


# ---------------------------------------------------------------------------
# skills routes
# ---------------------------------------------------------------------------


class TestSkillsList:
    def test_success(self, client: TestClient):
        mock_reg = MagicMock()
        mock_reg.list_all.return_value = [{"id": "s1"}]
        with patch("app.infrastructure.skills.get_skill_registry", return_value=mock_reg):
            r = client.get("/api/skills/list")
            assert r.json()["success"] is True

    def test_error(self, client: TestClient):
        with patch(
            "app.infrastructure.skills.get_skill_registry",
            side_effect=RuntimeError("fail"),
        ):
            r = client.get("/api/skills/list")
            assert r.status_code == 500


class TestSkillsInfo:
    def test_found(self, client: TestClient):
        mock_reg = MagicMock()
        mock_reg.get.return_value = {
            "name": "test",
            "description": "desc",
            "keywords": [],
            "category": "gen",
        }
        with patch("app.infrastructure.skills.get_skill_registry", return_value=mock_reg):
            r = client.get("/api/skills/info/s1")
            assert r.json()["success"] is True

    def test_not_found(self, client: TestClient):
        mock_reg = MagicMock()
        mock_reg.get.return_value = None
        with patch("app.infrastructure.skills.get_skill_registry", return_value=mock_reg):
            r = client.get("/api/skills/info/missing")
            assert r.status_code == 404


class TestToolsExecute:
    def test_unknown_tool_never_dispatches(self, client: TestClient):
        with patch(
            "app.application.tools.registered_capabilities.execute_registered_capability"
        ) as run:
            response = client.post("/api/tools/execute", json={"tool_id": "unregistered"})
        assert response.status_code == 400
        assert response.json()["error_code"] == "tool_contract_unavailable"
        run.assert_not_called()

    def test_removed_skill_alias_has_no_route(self, client: TestClient):
        response = client.post("/api/skills/execute", json={"tool_id": "products"})
        assert response.status_code == 404


# ---------------------------------------------------------------------------
# admin_llm_reload
# ---------------------------------------------------------------------------


class TestAdminLlmReload:
    def test_success(self, client: TestClient):
        import app.infrastructure.llm.providers.registry as reg_mod

        old_registry = reg_mod._registry
        with patch.object(reg_mod, "_registry", None):
            r = client.post("/api/admin/llm/reload")
            assert r.json()["success"] is True


def test_maintenance_denial_uses_signed_actor_and_never_calls_service(client, trusted_actor):
    client.headers.update(trusted_actor(role="user").headers)
    service = MagicMock()
    with patch(
        "app.application.facades.session_facade.get_system_service",
        return_value=service,
    ):
        response = client.post("/api/system/printer", json={"printer_name": "HP"})
    assert response.status_code == 403
    assert response.json()["error_code"] == "tool_permission_denied"
    service.set_default_printer.assert_not_called()


def test_maintenance_admin_uses_shared_approval_with_own_identity(trusted_actor, local_tools):
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(tools_execute_router)
    admin = trusted_actor(role="admin")
    client = TestClient(
        app,
        raise_server_exceptions=False,
        headers={**admin.headers, "Idempotency-Key": uuid.uuid4().hex},
    )
    service = MagicMock()
    service.set_default_printer.return_value = {"success": True}
    with patch(
        "app.application.facades.session_facade.get_system_service",
        return_value=service,
    ):
        response = client.post("/api/system/printer", json={"printer_name": "HP"})
    _assert_pending(response)
    service.set_default_printer.assert_not_called()


def test_restore_waits_for_approval_even_for_applicant_admin(
    trusted_actor, local_tools, monkeypatch
):
    app = FastAPI()
    app.include_router(routes.router)
    app.include_router(tools_execute_router)
    admin = trusted_actor(role="admin")
    client = TestClient(
        app,
        raise_server_exceptions=False,
        headers={**admin.headers, "Idempotency-Key": uuid.uuid4().hex},
    )
    from sqlalchemy import text

    from app.application.approval_workspace_app_service import approve_request
    from app.infrastructure.tenant_scope import tenant_scope

    monkeypatch.setattr("app.db.session.SessionLocal", admin.factory)
    service = MagicMock()
    service.restore_database.return_value = {"success": True}
    with patch(
        "app.application.facades.session_facade.get_database_service",
        return_value=service,
    ):
        response = client.post("/api/database/restore", json={"backup_file": "test.sql"})
        assert response.status_code == 202, response.text
        assert response.json()["error_code"] == "approval_required"
        service.restore_database.assert_not_called()
        with admin.factory() as db:
            row = db.execute(
                text("SELECT id, applicant_id, tenant_id FROM approval_requests")
            ).one()
            assert (row.applicant_id, row.tenant_id) == (admin.user_id, admin.tenant_id)
        with tenant_scope(admin.tenant_id):
            from app.application.agent_orchestrator import AgentOrchestrator

            current = AgentOrchestrator().get_run(response.json()["run_id"])
            assert current is not None and current.status == "waiting_user", current
            receipt = approve_request(row.id, admin.request, body={}, x_user_id=None)
        if hasattr(receipt, "body"):
            receipt = json.loads(receipt.body)
        assert receipt["success"] is False
        run = AgentOrchestrator().get_run(response.json()["run_id"])
        assert run.status == "blocked"
        assert run.tool_calls[0].metadata["verification"]["accepted"] is False
        assert "durable_workflow_snapshot" not in json.dumps(receipt)
        assert "_actor_authorization" not in json.dumps(receipt)
        with tenant_scope(admin.tenant_id):
            repeated = approve_request(row.id, admin.request, body={}, x_user_id=None)
        if hasattr(repeated, "body"):
            repeated = json.loads(repeated.body)
        assert repeated["success"] is False
        service.restore_database.assert_called_once_with("test.sql")
