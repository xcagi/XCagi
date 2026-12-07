"""Explicit two-repository contract test. Set KELLAI_BACKEND and KELLAI_PYTHON to run."""

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.application.tools import kellai
from app.infrastructure import kellai_client
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.kellai_credentials import kellai_keyring as kellai_keyring
from tests.test_services.test_kellai_tools import PARAMS, _observe
from tests.test_services.test_kellai_tools import approved as approved
from tests.test_services.test_kellai_tools import authorized as authorized


@pytest.fixture
def chatwoot():
    class Chatwoot(BaseHTTPRequestHandler):
        def reply(self, data):
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/api/v1/accounts/7/conversations/28":
                self.reply({"id": 28, "inbox_id": 11, "can_reply": True})
            elif path == "/api/v1/accounts/7/conversations/28/messages":
                self.reply({"payload": [self.server.message]})
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path != "/api/v1/accounts/7/conversations/28/messages":
                self.send_error(404)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self.server.writes.append(body)
            self.server.message = {
                **body,
                "id": 91,
                "inbox_id": 11,
                "conversation_id": 28,
                "status": "sent",
            }
            self.reply(self.server.message)

    with ThreadingHTTPServer(("127.0.0.1", 0), Chatwoot) as server:
        server.writes = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def live_gateway(chatwoot, tmp_path, monkeypatch):
    backend = Path(os.environ["KELLAI_BACKEND"]).resolve(strict=True)
    python = Path(os.environ["KELLAI_PYTHON"]).absolute()
    seed = Path(__file__).resolve().parents[1] / "fixtures" / "kellai_http_server.py"
    ready = tmp_path / "gateway.json"
    provider = f"http://127.0.0.1:{chatwoot.server_port}"
    env = {
        "PATH": os.defpath,
        "HOME": str(tmp_path),
        "PYTHONPATH": str(backend),
        "KELLAI_DATA_DIR": str(tmp_path / "kellai"),
        "KELLAI_CHANNEL_WORKER_ENABLED": "0",
        "TEST_PAIRING_TOKEN": "test-token-" + "x" * 40,
    }
    with subprocess.Popen(
        [str(python), str(seed), provider, str(ready)], env=env, cwd=tmp_path
    ) as proc:
        try:
            deadline = time.monotonic() + 25
            while not ready.exists():
                assert proc.poll() is None, "Kellai exited before readiness"
                assert time.monotonic() < deadline, "Kellai start timed out"
                time.sleep(0.05)
            desc = json.loads(ready.read_text())
            monkeypatch.setattr(
                kellai_client,
                "_BASE",
                f"http://127.0.0.1:{desc['port']}/api/kellai/integrations/xcmax/",
            )
            for key in ("customer_id", "contact_id"):
                monkeypatch.setitem(PARAMS, key, desc[key])
            yield
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


def test_two_services_confirm_original_delivery_once(live_gateway, chatwoot, request):
    # Seed the approved plan only after the isolated recipient has its real local ID.
    _, run, step, context = request.getfixturevalue("approved")
    result = kellai.execute_kellai("send", dict(PARAMS), context)
    assert result.get("execution_state") == "pending", result
    receipt = result["provider_receipt"]
    assert receipt["provider_state"] == "accepted" and receipt["persisted"] is True
    assert receipt["task_id"] == run.run_id
    assert receipt["approval_id"] == run.metadata["approval_receipt"]["grant_id"]
    assert receipt["request_id"] == chatwoot.message["content_attributes"]["kellai_request_id"]
    assert _observe(run, step, context, result)["code"] == "result_delivery_confirmation_pending"
    chatwoot.message["status"] = "delivered"
    report = _observe(run, step, context, result)
    assert report["accepted"] is True, report
    evidence = report["checks"][0]["evidence"]
    assert evidence["provider_message_id"] == "91" and evidence["provider_source"] == "chatwoot_api"
    chatwoot.message["content"] = "Other original"
    assert _observe(run, step, context, result)["accepted"] is False
    chatwoot.message["content"] = PARAMS["content"]
    chatwoot.message["content_attributes"]["kellai_request_id"] = "other-request"
    assert _observe(run, step, context, result)["accepted"] is False
    assert len(chatwoot.writes) == 1
