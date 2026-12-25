"""Tests for app.fastapi_routes.desktop_runtime — coverage ramp C3.3-a.

Covers:
* ``GET /api/desktop/status`` happy / corrupt profile / missing dirs.
* ``POST /api/desktop/model/download`` request validation and download call.
"""

from __future__ import annotations

import json
from contextlib import contextmanager as _shared_scope_contextmanager
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes.desktop_runtime import router
from tests.fixtures.xiaox_qualification import synthetic_qualification


@_shared_scope_contextmanager
def _shared_scope_status_includes_db_recovery_0():
    with (
        patch(
            "app.fastapi_routes.desktop_runtime.ensure_desktop_dirs",
            return_value={
                "root": Path("/tmp/x"),
                "data": Path("/tmp/x/data"),
                "mods": Path("/tmp/x/mods"),
                "models": Path("/tmp/x/models"),
            },
        ),
        patch(
            "app.fastapi_routes.desktop_runtime.load_or_create_profile",
            return_value=(MagicMock(), MagicMock()),
        ),
        patch("app.fastapi_routes.desktop_runtime.resolve_storage_mode", return_value="sqlite"),
        patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=True),
    ):
        yield None


@pytest.fixture
def client() -> TestClient:
    from unittest.mock import MagicMock

    from app.infrastructure.auth.dependencies import get_logged_in_user

    app = FastAPI()
    app.state.mods_full_load_done = True
    app.state.mods_background_load_scheduled = False
    app.include_router(router)
    app.dependency_overrides[get_logged_in_user] = lambda: MagicMock(id=1, is_active=True)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def anon_client() -> TestClient:
    app = FastAPI()
    app.state.mods_full_load_done = True
    app.state.mods_background_load_scheduled = False
    app.include_router(router)
    with TestClient(app) as test_client:
        yield test_client


def test_no_qualification_endpoint_even_for_older_clients(client, anon_client):
    with patch("app.infrastructure.xiaox.qualification.qualify_runtime") as probe:
        assert client.post("/api/desktop/agent-runtime/qualification", json={"retry": True}).status_code == 404
        assert client.get("/api/desktop/agent-runtime/qualification").status_code == 404
        assert anon_client.get("/api/desktop/agent-runtime/model").status_code in {401, 403}
    probe.assert_not_called()


def test_model_configuration_only_reads_current_account(client, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.delenv("XCAGI_AGENT_RUNTIME_CONFIG", raising=False)
    with (
        patch("app.application.agent_runtime.configuration.configured_account_model",
              return_value=SimpleNamespace(model="current-model")) as read,
        patch("app.infrastructure.xiaox.qualification.qualify_runtime") as probe,
    ):
        response = client.get("/api/desktop/agent-runtime/model?owner=another-account")
    read.assert_called_once_with("1")
    probe.assert_not_called()
    assert response.json() == {"managed_by": "account", "route": {"model": "current-model"}}
    assert response.headers["cache-control"] == "no-store"


class TestDesktopStatus:
    def test_returns_full_status(self, client: TestClient) -> None:
        with (
            patch(
                "app.fastapi_routes.desktop_runtime.ensure_desktop_dirs",
                return_value={
                    "root": Path("/tmp/x"),
                    "data": Path("/tmp/x/data"),
                    "mods": Path("/tmp/x/mods"),
                    "models": Path("/tmp/x/models"),
                },
            ),
            patch(
                "app.fastapi_routes.desktop_runtime.load_or_create_profile",
                return_value=(MagicMock(), MagicMock()),
            ),
            patch("app.fastapi_routes.desktop_runtime.resolve_storage_mode", return_value="sqlite"),
            patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=True),
            patch(
                "app.fastapi_app.startup_timing.startup_timing_snapshot",
                return_value={"phase1": 1.2},
            ),
        ):
            r = client.get("/api/desktop/status")
        assert r.status_code == 200
        data = r.json()
        assert data["desktopMode"] is True
        assert "startup_timing" in data or "timing" in data or data.get("storageMode") == "sqlite"

    def test_status_no_startup_timing_module(self, client: TestClient) -> None:
        with (
            patch(
                "app.fastapi_routes.desktop_runtime.ensure_desktop_dirs",
                return_value={
                    "root": Path("/tmp/x"),
                    "data": Path("/tmp/x/data"),
                    "mods": Path("/tmp/x/mods"),
                    "models": Path("/tmp/x/models"),
                },
            ),
            patch(
                "app.fastapi_routes.desktop_runtime.load_or_create_profile",
                return_value=(MagicMock(), MagicMock()),
            ),
            patch(
                "app.fastapi_routes.desktop_runtime.resolve_storage_mode", return_value="postgres"
            ),
            patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=False),
            patch(
                "app.fastapi_app.startup_timing.startup_timing_snapshot",
                side_effect=ImportError("module missing"),
            ),
        ):
            r = client.get("/api/desktop/status")
        assert r.status_code == 200
        data = r.json()
        assert data["desktopMode"] is False

    def test_status_includes_db_recovery_ok_when_env_unset(self, client: TestClient) -> None:
        """未设置 XCAGI_DESKTOP_DB_RECOVERY 时 dbRecovery.action 应为 'ok'。"""
        import os as _os

        _os.environ.pop("XCAGI_DESKTOP_DB_RECOVERY", None)
        with _shared_scope_status_includes_db_recovery_0():
            r = client.get("/api/desktop/status")
        data = r.json()
        assert data["dbRecovery"]["action"] == "ok"
        assert "lastBackup" in data

    def test_status_includes_db_recovery_restored(self, client: TestClient, monkeypatch) -> None:
        """XCAGI_DESKTOP_DB_RECOVERY=restored:xxx 时 dbRecovery 应反映恢复来源。"""
        monkeypatch.setenv("XCAGI_DESKTOP_DB_RECOVERY", "restored:xcagi-v1-20260705.db")
        with _shared_scope_status_includes_db_recovery_0():
            r = client.get("/api/desktop/status")
        data = r.json()
        assert data["dbRecovery"]["action"] == "restored"
        assert data["dbRecovery"]["detail"] == "xcagi-v1-20260705.db"

    def test_status_includes_db_recovery_corrupt_no_backup(
        self, client: TestClient, monkeypatch
    ) -> None:
        """XCAGI_DESKTOP_DB_RECOVERY=corrupt_no_backup 时 dbRecovery.action 应为 'corrupt_no_backup'。"""
        monkeypatch.setenv("XCAGI_DESKTOP_DB_RECOVERY", "corrupt_no_backup")
        with _shared_scope_status_includes_db_recovery_0():
            r = client.get("/api/desktop/status")
        data = r.json()
        assert data["dbRecovery"]["action"] == "corrupt_no_backup"


class TestMobilePairingStatus:
    """``GET /api/desktop/mobile-pairing-status`` — 桌面设置页「移动端连接」绑定状态。"""

    def test_requires_login(self, anon_client: TestClient) -> None:
        r = anon_client.get("/api/desktop/mobile-pairing-status")
        assert r.status_code == 401

    def test_not_paired_when_no_relay_cached(self, client: TestClient) -> None:
        with patch(
            "app.application.facades.mobile_relay_facade.cached_desktop_relay_payload",
            return_value=None,
        ):
            r = client.get("/api/desktop/mobile-pairing-status")
        assert r.status_code == 200
        data = r.json()
        assert data == {"paired": False, "mobileUsername": "", "lastRelaySyncAt": 0}

    def test_paired_with_mobile_username(self, client: TestClient) -> None:
        with patch(
            "app.application.facades.mobile_relay_facade.cached_desktop_relay_payload",
            return_value={
                "paired": True,
                "mobile_username": "李雷",
                "last_relay_sync_at": 1_700_000_000,
            },
        ):
            r = client.get("/api/desktop/mobile-pairing-status")
        assert r.status_code == 200
        data = r.json()
        assert data == {"paired": True, "mobileUsername": "李雷", "lastRelaySyncAt": 1_700_000_000}

    def test_recoverable_error_falls_back_to_not_paired(self, client: TestClient) -> None:
        with patch(
            "app.application.facades.mobile_relay_facade.cached_desktop_relay_payload",
            side_effect=OSError("disk unavailable"),
        ):
            r = client.get("/api/desktop/mobile-pairing-status")
        assert r.status_code == 200
        assert r.json() == {"paired": False, "mobileUsername": "", "lastRelaySyncAt": 0}


class TestDownloadModel:
    def test_support_bundle_requires_login(self, anon_client: TestClient) -> None:
        with patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=True):
            r = anon_client.get("/api/desktop/support-bundle")
        assert r.status_code == 401

    def test_invalid_request_body(self, client: TestClient) -> None:
        r = client.post("/api/desktop/models/download", json={})
        assert r.status_code == 422
        assert {tuple(error["loc"]) for error in r.json()["detail"]} == {
            ("body", field) for field in ("name", "version", "url", "sha256")
        }

    def test_successful_download_returns_downloaded_asset(self, client: TestClient) -> None:
        with (
            patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=True),
            patch("app.fastapi_routes.desktop_runtime.download_model") as dl,
        ):
            dl.return_value = "/tmp/model.bin"
            r = client.post(
                "/api/desktop/models/download",
                json={
                    "name": "test-model",
                    "version": "1.0.0",
                    "url": "https://example.com/m.bin",
                    "sha256": "abc123",
                    "size": 1024,
                },
            )
        assert r.status_code == 200, r.text
        assert r.json() == {"success": True, "path": "/tmp/model.bin"}
        dl.assert_called_once()
        asset = dl.call_args.args[0]
        assert (asset.name, asset.version, asset.url, asset.sha256, asset.size) == (
            "test-model",
            "1.0.0",
            "https://example.com/m.bin",
            "abc123",
            1024,
        )


class TestCrashReport:
    def test_json_report_is_saved_without_login(
        self, anon_client: TestClient, tmp_path: Path
    ) -> None:
        dirs = {"root": tmp_path}
        with (
            patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=True),
            patch(
                "app.fastapi_routes.desktop_runtime.ensure_desktop_dirs",
                return_value=dirs,
            ),
        ):
            response = anon_client.post(
                "/api/desktop/crash-report",
                json={"type": "unhandledRejection", "error": "boom"},
            )

        assert response.status_code == 200
        saved = response.json()["file"]
        payload = json.loads((tmp_path / "crash-reports" / saved).read_text())
        assert payload["error"] == "boom"

    def test_report_rejects_non_desktop_runtime(self, anon_client: TestClient) -> None:
        with patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=False):
            response = anon_client.post("/api/desktop/crash-report", json={"error": "boom"})
        assert response.status_code == 409

    def test_minidump_report_is_saved(self, anon_client: TestClient, tmp_path: Path) -> None:
        with (
            patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=True),
            patch(
                "app.fastapi_routes.desktop_runtime.ensure_desktop_dirs",
                return_value={"root": tmp_path},
            ),
        ):
            response = anon_client.post(
                "/api/desktop/crash-report",
                files={"minidump": ("renderer.dmp", b"minidump", "application/octet-stream")},
            )

        assert response.status_code == 200
        saved = response.json()["files"]
        assert len(saved) == 1
        assert (tmp_path / "crash-reports" / saved[0]).read_bytes() == b"minidump"

    def test_report_rejects_unsupported_content_type(
        self, anon_client: TestClient, tmp_path: Path
    ) -> None:
        with (
            patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=True),
            patch(
                "app.fastapi_routes.desktop_runtime.ensure_desktop_dirs",
                return_value={"root": tmp_path},
            ),
        ):
            response = anon_client.post(
                "/api/desktop/crash-report",
                content=b"boom",
                headers={"content-type": "text/plain"},
            )
        assert response.status_code == 415


class TestCrashReportClientDisconnect:
    def test_disconnect_returns_204_without_raising(self, tmp_path: Path) -> None:
        import asyncio
        from types import SimpleNamespace

        from starlette.requests import ClientDisconnect

        from app.fastapi_routes.desktop_runtime import receive_crash_report

        class _DisconnectingRequest:
            headers = {"content-type": "application/json"}
            client = SimpleNamespace(host="testclient")

            async def body(self):
                raise ClientDisconnect()

        with (
            patch("app.fastapi_routes.desktop_runtime.is_desktop_mode", return_value=True),
            patch(
                "app.fastapi_routes.desktop_runtime.ensure_desktop_dirs",
                return_value={"root": tmp_path},
            ),
        ):
            response = asyncio.run(receive_crash_report(_DisconnectingRequest()))

        assert response.status_code == 204


class TestDesktopDeploymentModes:
    def test_deployment_status_uses_ssot_catalog(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
        monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'data' / 'xcagi.db'}")

        r = client.get("/api/desktop/deployment")

        assert r.status_code == 200
        data = r.json()
        assert data["success"] is True
        assert data["currentMode"] == "safe"
        assert {item["id"] for item in data["modes"]} >= {
            "absolute_safe",
            "safe",
            "performance",
        }
        assert data["effective"]["databaseMode"] == "local_sqlite"

    def test_mode_change_preserves_existing_postgres_profile(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from app.desktop_runtime.database_profile import save_profile

        monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
        url = "postgresql+psycopg://u:sensitive-fixture-password@db/company"
        path, _ = save_profile(
            tmp_path, {"mode": "remote", "remote": {"enabled": True, "database_url": url}}
        )
        original = path.read_bytes()
        response = client.put("/api/desktop/deployment", json={"mode": "absolute_safe"})
        assert response.status_code == 200
        assert path.read_bytes() == original
        assert response.json()["database"]["storageMode"] == "remote_postgresql"
        assert "sensitive-fixture-password" not in response.text

    def test_performance_mode_keeps_local_database(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")

        r = client.put("/api/desktop/deployment", json={"mode": "performance"})

        assert r.status_code == 200
        assert r.json()["database"]["storageMode"] == "local_sqlite"
        assert r.json()["effective"]["performanceProfile"] == "performance"

    def test_performance_mode_writes_profiles_and_sync_plan(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
        monkeypatch.delenv("DATABASE_URL", raising=False)
        monkeypatch.delenv("XCAGI_DESKTOP_DATABASE_URL", raising=False)
        pg_url = "postgresql+psycopg://user:secret@127.0.0.1:5432/xcagi"

        r = client.put(
            "/api/desktop/deployment",
            json={
                "mode": "safe",
                "databaseMode": "remote_postgresql",
                "postgresUrl": pg_url,
                "aiMode": "offline",
                "performanceProfile": "balanced",
            },
        )

        assert r.status_code == 200
        data = r.json()
        assert data["success"] is True
        assert data["mode"] == "safe"
        assert data["database"]["storageMode"] == "remote_postgresql"
        assert data["syncPlan"] is None
        assert data["effective"]["aiMode"] == "offline"
        assert data["effective"]["performanceProfile"] == "balanced"
        db_profile = json.loads((tmp_path / "config" / "database.json").read_text())
        deployment_profile = json.loads((tmp_path / "config" / "deployment.json").read_text())
        assert db_profile["mode"] == "remote"
        assert db_profile["remote"]["enabled"] is True
        assert db_profile["remote"]["database_url"] == pg_url
        assert deployment_profile["mode"] == "safe"

    def test_absolute_safe_mode_returns_to_local_sqlite(
        self, client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")

        r = client.put("/api/desktop/deployment", json={"mode": "absolute_safe"})

        assert r.status_code == 200
        data = r.json()
        assert data["mode"] == "absolute_safe"
        assert data["database"]["storageMode"] == "local_sqlite"
        db_profile = json.loads((tmp_path / "config" / "database.json").read_text())
        assert db_profile["mode"] == "local"
        assert db_profile["remote"]["enabled"] is False


@pytest.mark.parametrize("target", ["local_sqlite", "remote_postgresql"])
def test_database_change_preserves_existing_remote_store(client, tmp_path, monkeypatch, target):
    from app.desktop_runtime.database_profile import save_profile
    from app.desktop_runtime.deployment_modes import save_deployment_profile

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    path, _ = save_profile(
        tmp_path,
        {
            "mode": "remote",
            "remote": {"enabled": True, "database_url": "postgresql://u:secret@old/company"},
        },
    )
    deployment, _ = save_deployment_profile(tmp_path, "safe")
    before = (path.read_bytes(), deployment.read_bytes())
    payload = {"mode": "absolute_safe", "databaseMode": target}
    if target == "remote_postgresql":
        payload["postgresUrl"] = "postgresql://u:newsecret@new/company"
    response = client.put("/api/desktop/deployment", json=payload)
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "MIGRATION_REQUIRED"
    assert (path.read_bytes(), deployment.read_bytes()) == before
    assert "secret" not in response.text


def test_sqlite_migration_gate_keeps_data_and_all_profiles(client, tmp_path, monkeypatch):
    from app.desktop_runtime.database_profile import save_profile
    from app.desktop_runtime.deployment_modes import save_deployment_profile

    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    path, _ = save_profile(tmp_path, {"mode": "local"})
    deployment, _ = save_deployment_profile(tmp_path, "safe")
    (tmp_path / "data").mkdir()
    database = tmp_path / "data" / "xcagi.db"
    database.write_bytes(b"existing enterprise data")
    before = (path.read_bytes(), deployment.read_bytes(), database.read_bytes())
    response = client.put(
        "/api/desktop/deployment",
        json={
            "mode": "performance",
            "databaseMode": "remote_postgresql",
            "postgresUrl": "postgresql://u:secret@db/company",
        },
    )
    assert response.status_code == 409
    assert response.json()["detail"]["code"] == "MIGRATION_REQUIRED"
    assert (path.read_bytes(), deployment.read_bytes(), database.read_bytes()) == before


def test_axes_round_trip_does_not_reapply_legacy_preset(client, tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    axes = {"networkScope": "lan", "aiMode": "online", "performanceProfile": "performance"}
    response = client.put("/api/desktop/deployment", json={"mode": "absolute_safe", **axes})
    assert response.status_code == 200
    assert client.get("/api/desktop/deployment").json()["effective"].items() >= axes.items()
    response = client.put("/api/desktop/deployment", json={"aiMode": "offline"})
    assert response.status_code == 200
    assert response.json()["effective"] == {
        **axes,
        "aiMode": "offline",
        "databaseMode": "local_sqlite",
    }


@pytest.mark.parametrize(
    "patch", [{"mode": "safe"}, {"mode": "safe", "performanceProfile": "balanced"}]
)
def test_same_preset_replay_preserves_explicit_axes(client, tmp_path, monkeypatch, patch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    axes = {"networkScope": "lan", "aiMode": "offline", "performanceProfile": "performance"}
    assert client.put("/api/desktop/deployment", json={"mode": "safe", **axes}).status_code == 200
    db = tmp_path / "config" / "database.json"
    original_db = db.read_bytes()
    response = client.put("/api/desktop/deployment", json=patch)
    assert response.status_code == 200
    expected = {**axes, **{key: value for key, value in patch.items() if key in axes}}
    assert response.json()["effective"] == {**expected, "databaseMode": "local_sqlite"}
    assert client.get("/api/desktop/deployment").json()["effective"].items() >= expected.items()
    assert db.read_bytes() == original_db


def test_different_preset_applies_defaults_without_overriding_explicit_axis(client, tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    assert client.put("/api/desktop/deployment", json={"mode": "safe", "networkScope": "lan"}).status_code == 200
    response = client.put("/api/desktop/deployment", json={"mode": "performance", "aiMode": "offline"})
    assert response.status_code == 200
    expected = {
        "networkScope": "public", "aiMode": "offline",
        "performanceProfile": "performance", "databaseMode": "local_sqlite",
    }
    assert response.json()["effective"] == expected
    assert client.get("/api/desktop/deployment").json()["effective"].items() >= expected.items()


def test_legacy_mode_profile_is_read_without_rewrite(client, tmp_path, monkeypatch):
    monkeypatch.setenv("XCAGI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    path = tmp_path / "config" / "deployment.json"
    path.parent.mkdir()
    path.write_bytes(b'{"version": 1, "mode": "absolute_safe"}')
    original = path.read_bytes()
    result = client.get("/api/desktop/deployment")
    assert result.status_code == 200
    assert result.json()["effective"]["aiMode"] == "offline"
    assert path.read_bytes() == original


def test_external_sqlite_file_also_requires_reconciled_migration(client, tmp_path, monkeypatch):
    root = tmp_path / "desktop"
    existing = tmp_path / "elsewhere.db"
    existing.write_bytes(b"existing external enterprise data")
    monkeypatch.setenv("XCAGI_DATA_DIR", str(root))
    monkeypatch.setenv("XCAGI_DESKTOP_MODE", "1")
    monkeypatch.setenv("XCAGI_DESKTOP_DATABASE_URL", f"sqlite:///{existing}")
    result = client.put(
        "/api/desktop/deployment",
        json={
            "databaseMode": "remote_postgresql",
            "postgresUrl": "postgresql://user:secret@db/company",
        },
    )
    assert result.status_code == 409
    assert result.json()["detail"]["code"] == "MIGRATION_REQUIRED"
    assert existing.read_bytes() == b"existing external enterprise data"
