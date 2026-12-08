"""Tests for app.domain.app_pure.admin_deploy_push — additional coverage ramp."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from app.domain.app_pure import admin_deploy_push as deploy
from app.domain.app_pure.admin_deploy_push import (
    DeployJob,
    DeployStep,
    _build_steps,
    _fetch_json_url,
    _fhd_root,
    _hub_remote_dir,
    _local_git_sha,
    _local_version,
    _probe_enterprise_runtime,
    _read_local_manifest,
    check_deploy_updates,
    get_deploy_job,
    start_deploy_push,
)


def _consume_scheduled_coroutine(coro):
    """Model create_task ownership without leaving an un-awaited test coroutine."""
    coro.close()
    return Mock()


# ========================= _hub_remote_dir ====================================


class TestHubRemoteDir:
    def test_default_stable(self):
        with patch.dict(os.environ, {"FHD_PUSH_REMOTE_DIR": ""}, clear=False):
            result = _hub_remote_dir("stable")
            assert result == "/var/www/update/releases/stable/server"

    def test_custom_dir(self):
        with patch.dict(os.environ, {"FHD_PUSH_REMOTE_DIR": "/custom/path"}, clear=False):
            result = _hub_remote_dir("staging")
            assert result == "/custom/path"

    def test_staging_channel(self):
        with patch.dict(os.environ, {"FHD_PUSH_REMOTE_DIR": ""}, clear=False):
            result = _hub_remote_dir("staging")
            assert result == "/var/www/update/releases/staging/server"


# ========================= _fetch_json_url ====================================


class TestFetchJsonUrl:
    @patch("app.domain.app_pure.admin_deploy_push.urllib.request.urlopen")
    def test_success(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps({"key": "value"}).encode()
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp
        result = _fetch_json_url("http://example.com/manifest.json")
        assert result == {"key": "value"}

    @patch("app.domain.app_pure.admin_deploy_push.urllib.request.urlopen")
    def test_network_error(self, mock_urlopen):
        mock_urlopen.side_effect = OSError("connection refused")
        result = _fetch_json_url("http://example.com/manifest.json")
        assert result is None

    @patch("app.domain.app_pure.admin_deploy_push.urllib.request.urlopen")
    def test_invalid_json(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = b"not json"
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp
        result = _fetch_json_url("http://example.com/manifest.json")
        assert result is None

    @patch("app.domain.app_pure.admin_deploy_push.urllib.request.urlopen")
    def test_non_dict_json(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps([1, 2, 3]).encode()
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp
        result = _fetch_json_url("http://example.com/manifest.json")
        assert result is None


# ========================= _probe_enterprise_runtime ==========================


class TestProbeEnterpriseRuntime:
    @patch("app.domain.app_pure.admin_deploy_push._ENTERPRISE_PROBE.open")
    def test_reachable(self, mock_urlopen):
        mock_resp = MagicMock()
        mock_resp.read.return_value = json.dumps(
            {"version": "10.0.0", "deploy_sha256": "abc123"}
        ).encode()
        mock_resp.__enter__ = MagicMock(return_value=mock_resp)
        mock_resp.__exit__ = MagicMock(return_value=False)
        mock_urlopen.return_value = mock_resp
        result = _probe_enterprise_runtime()
        assert result["reachable"] is True
        assert result["version"] == "10.0.0"
        assert result["deploy_sha256"] == "abc123"
        assert "latency_ms" in result

    def test_reads_full_current_runtime_receipt(self, monkeypatch):
        from io import BytesIO

        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from app.fastapi_routes.mounts.health import register_health_routes

        base = "https://enterprise.example.test:7443"
        digest = "a" * 64
        monkeypatch.setenv("XCMAX_ENTERPRISE_HEALTH_BASE_URL", base)
        monkeypatch.setenv("XCAGI_ARTIFACT_SHA256", digest)
        enterprise = FastAPI(version="10.0.0")
        enterprise.state.runtime_components = {"inventory": {"ok": True, "detail": "x" * 5000}}
        register_health_routes(enterprise)
        client = TestClient(enterprise)

        def request_health(request, *, timeout):
            assert request.full_url == f"{base}/api/health?lite=true"
            response = client.get("/api/health?lite=true")
            assert response.status_code == 200 and len(response.content) > 4096
            return BytesIO(response.content)

        with patch.object(deploy._ENTERPRISE_PROBE, "open", side_effect=request_health):
            result = _probe_enterprise_runtime()
        assert (result["host"], result["port"]) == ("enterprise.example.test", 7443)
        assert result["reachable"] and result["deploy_sha256"] == digest

    def test_redirect_cannot_confirm_another_runtime(self, monkeypatch):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

        paths = []
        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                paths.append(self.path)
                self.send_response(302)
                self.send_header("Location", "/other-runtime")
                self.end_headers()

        with ThreadingHTTPServer(("127.0.0.1", 0), Redirect) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                monkeypatch.setenv("XCMAX_ENTERPRISE_HEALTH_BASE_URL", f"http://127.0.0.1:{server.server_port}")
                assert _probe_enterprise_runtime()["reachable"] is False
            finally:
                server.shutdown()
                thread.join()
        assert paths == ["/api/health?lite=true"]

    @pytest.mark.parametrize(
        "body",
        [
            b"[]", b'{"service":"modstore","version":"1"}', b"x" * 65537,
            b'{"version":"1","deploy_sha256":true}',
            b'{"service":"xcagi-fastapi","version":"1","status":"invalid"}',
        ],
    )
    def test_wrong_service_or_invalid_reply(self, body):
        from io import BytesIO

        with patch.object(deploy._ENTERPRISE_PROBE, "open", return_value=BytesIO(body)):
            result = _probe_enterprise_runtime()
        assert result["reachable"] is False
        assert not result["deploy_sha256"]

    @patch("app.domain.app_pure.admin_deploy_push._ENTERPRISE_PROBE.open")
    def test_unreachable(self, mock_urlopen):
        mock_urlopen.side_effect = OSError("timeout")
        result = _probe_enterprise_runtime()
        assert result["reachable"] is False
        assert result["error"] is not None


# ========================= _read_local_manifest ==============================


class TestReadLocalManifest:
    def test_no_manifest_file(self, tmp_path):
        result = _read_local_manifest(tmp_path)
        assert result is None

    def test_valid_manifest(self, tmp_path):
        dist_dir = tmp_path / "dist" / "deploy"
        dist_dir.mkdir(parents=True)
        manifest = dist_dir / "fhd-manifest.json"
        manifest.write_text(json.dumps({"git_sha": "abc123"}))
        result = _read_local_manifest(tmp_path)
        assert result is not None
        assert result["git_sha"] == "abc123"

    def test_invalid_json(self, tmp_path):
        dist_dir = tmp_path / "dist" / "deploy"
        dist_dir.mkdir(parents=True)
        manifest = dist_dir / "fhd-manifest.json"
        manifest.write_text("not json")
        result = _read_local_manifest(tmp_path)
        assert result is None

    def test_non_dict_json(self, tmp_path):
        dist_dir = tmp_path / "dist" / "deploy"
        dist_dir.mkdir(parents=True)
        manifest = dist_dir / "fhd-manifest.json"
        manifest.write_text(json.dumps([1, 2, 3]))
        result = _read_local_manifest(tmp_path)
        assert result is None


# ========================= _local_version ====================================


class TestLocalVersion:
    def test_no_pyproject(self, tmp_path):
        result = _local_version(tmp_path)
        assert result == ""

    def test_pyproject_without_version(self, tmp_path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("[project]\nname = 'test'\n")
        result = _local_version(tmp_path)
        assert result == ""

    def test_pyproject_with_version(self, tmp_path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text('version = "9.5.0"\n')
        result = _local_version(tmp_path)
        assert result == "9.5.0"

    def test_pyproject_read_error(self, tmp_path):
        pyproject = tmp_path / "pyproject.toml"
        pyproject.write_text("version = ")
        result = _local_version(tmp_path)
        assert result == ""


# ========================= _build_steps ======================================


class TestBuildSteps:
    def test_default_steps(self):
        steps = _build_steps({})
        step_ids = [s.id for s in steps]
        assert "check" in step_ids
        assert "pack" in step_ids
        assert "push" in step_ids
        assert "frontend_build" in step_ids
        assert "frontend_push" in step_ids
        assert "verify" in step_ids

    def test_skip_pack(self):
        steps = _build_steps({"skip_pack": True})
        step_ids = [s.id for s in steps]
        assert "pack" not in step_ids
        assert "push" in step_ids

    def test_backend_only(self):
        steps = _build_steps({"include_frontend": False})
        step_ids = [s.id for s in steps]
        assert "frontend_build" not in step_ids
        assert "frontend_push" not in step_ids

    def test_frontend_only(self):
        steps = _build_steps({"include_backend": False})
        step_ids = [s.id for s in steps]
        assert "pack" not in step_ids
        assert "push" not in step_ids
        assert "frontend_build" in step_ids


# ========================= DeployJob / DeployStep ============================


class TestDeployJobToDict:
    def test_to_dict(self):
        job = DeployJob(
            job_id="test123",
            options={"channel": "stable"},
            steps=[DeployStep(id="check", label="Check")],
        )
        d = job.to_dict()
        assert d["job_id"] == "test123"
        assert d["status"] == "queued"
        assert len(d["steps"]) == 1
        assert d["steps"][0]["id"] == "check"


# ========================= get_deploy_job ====================================


class TestGetDeployJob:
    def test_not_found(self):
        result = get_deploy_job("nonexistent")
        assert result is None


# ========================= check_deploy_updates ==============================


class TestCheckDeployUpdates:
    @patch("app.domain.app_pure.admin_deploy_push._probe_enterprise_runtime")
    @patch("app.domain.app_pure.admin_deploy_push._fetch_json_url")
    @patch("app.domain.app_pure.admin_deploy_push._read_local_manifest")
    @patch("app.domain.app_pure.admin_deploy_push._local_version")
    @patch("app.domain.app_pure.admin_deploy_push._local_git_sha")
    @patch("app.domain.app_pure.admin_deploy_push._fhd_root")
    def test_full_check(self, mock_root, mock_sha, mock_ver, mock_manifest, mock_fetch, mock_probe):
        mock_root.return_value = Path("/tmp/fhd")
        mock_sha.return_value = "abc123def456"
        mock_ver.return_value = "10.0.0"
        mock_manifest.return_value = {"git_sha": "abc123def456"}
        mock_fetch.return_value = {
            "git_sha": "abc123def456",
            "sha256": "sha256abc",
            "version": "10.0.0",
        }
        mock_probe.return_value = {
            "reachable": True,
            "deploy_sha256": "sha256abc",
            "version": "10.0.0",
        }

        result = check_deploy_updates()
        assert result["admin_local"]["git_sha"] == "abc123def456"
        assert result["flags"]["up_to_date"] is True
        assert result["flags"]["needs_push"] is False

    @patch("app.domain.app_pure.admin_deploy_push._probe_enterprise_runtime")
    @patch("app.domain.app_pure.admin_deploy_push._fetch_json_url")
    @patch("app.domain.app_pure.admin_deploy_push._read_local_manifest")
    @patch("app.domain.app_pure.admin_deploy_push._local_version")
    @patch("app.domain.app_pure.admin_deploy_push._local_git_sha")
    @patch("app.domain.app_pure.admin_deploy_push._fhd_root")
    def test_needs_push(self, mock_root, mock_sha, mock_ver, mock_manifest, mock_fetch, mock_probe):
        mock_root.return_value = Path("/tmp/fhd")
        mock_sha.return_value = "newsha123456"
        mock_ver.return_value = "10.0.0"
        mock_manifest.return_value = None
        mock_fetch.return_value = {"git_sha": "oldsha123456", "sha256": "sha256old"}
        mock_probe.return_value = {"reachable": True, "deploy_sha256": "sha256old"}

        result = check_deploy_updates()
        assert result["flags"]["needs_push"] is True
        assert result["flags"]["needs_pack"] is True


# ========================= start_deploy_push =================================


class TestStartDeployPush:
    @patch("app.domain.app_pure.admin_deploy_push.asyncio.create_task")
    @patch("app.domain.app_pure.admin_deploy_push._JOB_LOCK")
    @patch("app.domain.app_pure.admin_deploy_push._ACTIVE_JOB", None)
    async def test_start_push_creates_job(self, mock_lock, mock_create_task):
        mock_create_task.side_effect = _consume_scheduled_coroutine
        mock_lock.__aenter__ = AsyncMock(return_value=None)
        mock_lock.__aexit__ = AsyncMock(return_value=False)

        job = await start_deploy_push({"channel": "staging"})
        assert job.job_id is not None
        assert job.status == "queued"
        assert len(job.steps) > 0

    @patch("app.domain.app_pure.admin_deploy_push.asyncio.create_task")
    @patch("app.domain.app_pure.admin_deploy_push._JOB_LOCK")
    @patch("app.domain.app_pure.admin_deploy_push._ACTIVE_JOB", None)
    async def test_start_push_default_options(self, mock_lock, mock_create_task):
        mock_create_task.side_effect = _consume_scheduled_coroutine
        mock_lock.__aenter__ = AsyncMock(return_value=None)
        mock_lock.__aexit__ = AsyncMock(return_value=False)

        job = await start_deploy_push()
        assert job.options["include_backend"] is True
        assert job.options["include_frontend"] is True
        assert job.options["skip_pack"] is False
        assert job.options["channel"] == "stable"


class TestDeployProbeExecution:
    @pytest.fixture(autouse=True)
    def reset_jobs(self, monkeypatch):
        monkeypatch.setattr(deploy, "_JOBS", {})
        monkeypatch.setattr(deploy, "_ACTIVE_JOB", None)
        monkeypatch.setattr(deploy, "_JOB_LOCK", asyncio.Lock())
        monkeypatch.setattr(
            deploy, "_run_shell_step", AsyncMock(side_effect=AssertionError("no real deployment"))
        )

    @pytest.mark.parametrize("hub_sha,expected", [("abc", "done"), ("old", "error"), ("", "error")])
    async def test_both_probes_off_loop(self, monkeypatch, hub_sha, expected):
        thread_ids = []

        def check(channel):
            thread_ids.append(threading.get_ident())
            return {"admin_local": {"git_sha": "abc"}, "update_hub": {"git_sha": hub_sha}}

        monkeypatch.setattr(deploy, "check_deploy_updates", check)
        opts = {"include_backend": False, "include_frontend": False}
        job = DeployJob("id", opts, steps=_build_steps(opts))
        await deploy._execute_deploy_job(job)
        assert job.status == expected
        assert [s.status for s in job.steps] == ["done", expected]
        assert job.finished_at is not None
        assert len(thread_ids) == 2
        assert all(i != threading.get_ident() for i in thread_ids)

    async def test_probe_error(self, monkeypatch):
        monkeypatch.setattr(deploy, "check_deploy_updates", Mock(side_effect=OSError("offline")))
        opts = {"include_backend": False, "include_frontend": False}
        job = DeployJob("id", opts, steps=_build_steps(opts))
        await deploy._execute_deploy_job(job)
        assert job.status == "error"
        assert job.error == "offline"
        assert [s.status for s in job.steps] == ["error", "pending"]

    async def test_cancel_during_read_only_probe(self, monkeypatch):
        entered = threading.Event()
        release = threading.Event()

        def check(channel):
            entered.set()
            release.wait(2)
            return {"admin_local": {"git_sha": "abc"}, "update_hub": {"git_sha": "abc"}}

        monkeypatch.setattr(deploy, "check_deploy_updates", check)
        opts = {"include_backend": False, "include_frontend": False}
        job = DeployJob("id", opts, steps=_build_steps(opts))
        monkeypatch.setattr(deploy, "_ACTIVE_JOB", job.job_id)
        task = asyncio.create_task(deploy._execute_deploy_job(job))
        try:
            assert await asyncio.to_thread(entered.wait, 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert job.status == "error"
            assert job.steps[0].status == "error"
            assert job.steps[1].status == "pending"
            assert deploy._ACTIVE_JOB is None
        finally:
            release.set()

    async def test_queued_job_excludes_second_job(self, monkeypatch):
        monkeypatch.setattr(
            deploy,
            "check_deploy_updates",
            Mock(return_value={"admin_local": {"git_sha": "abc"}, "update_hub": {"git_sha": "abc"}}),
        )
        opts = {"include_backend": False, "include_frontend": False}
        job = await start_deploy_push(opts)
        try:
            with pytest.raises(RuntimeError, match="已有推送任务"):
                await start_deploy_push(opts)
        finally:
            for _ in range(300):
                if job.finished_at is not None:
                    break
                await asyncio.sleep(0.01)
        assert job.status == "done"
