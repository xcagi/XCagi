"""Explicit two-repository contract test. Set KELLAI_BACKEND and KELLAI_PYTHON to run."""

import json
import os
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from app.application.tools import kellai
from app.infrastructure import kellai_client
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.fixtures.kellai_credentials import kellai_keyring as kellai_keyring
from tests.test_services.test_kellai_tools import PARAMS, _observe
from tests.test_services.test_kellai_tools import approved as approved
from tests.test_services.test_kellai_tools import authorized as authorized


@pytest.fixture
def platform():
    class Platform(BaseHTTPRequestHandler):
        def reply(self, data):
            raw = json.dumps(data).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path == "/oauth/userinfo/":
                self.reply({"data": {"nickname": "Synthetic sender"}})
            elif path == "/api/v1/accounts/7/conversations/28":
                self.reply({"id": 28, "inbox_id": 11, "can_reply": True})
            elif path == "/api/v1/accounts/7/conversations/28/messages":
                self.reply({"payload": [self.server.message, *self.server.replies]})
            else:
                self.send_error(404)

        def do_POST(self):
            if self.path == "/oauth/access_token/":
                grant = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
                if grant.get("code") != ["test-grant"]:
                    self.send_error(403)
                    return
                self.reply(
                    {
                        "data": {
                            "open_id": "isolated-sender",
                            "access_token": "isolated-access",
                            "refresh_token": "isolated-refresh",
                            "scope": "im.direct_message",
                        }
                    }
                )
                return
            if urlsplit(self.path).path == "/enterprise/im/message/send/":
                query = parse_qs(urlsplit(self.path).query)
                if query != {"open_id": ["isolated-sender"], "access_token": ["isolated-access"]}:
                    self.send_error(403)
                    return
                self.server.writes.append(
                    json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                )
                self.reply(
                    {"data": {"error_code": 0, "server_msg_id": "simulated-douyin-message-91"}}
                )
                return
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

    with ThreadingHTTPServer(("127.0.0.1", 0), Platform) as server:
        server.writes = []
        server.replies = []
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


@pytest.fixture
def live_gateway(platform, tmp_path, monkeypatch):
    backend = Path(os.environ["KELLAI_BACKEND"]).resolve(strict=True)
    python = Path(os.environ["KELLAI_PYTHON"]).absolute()
    seed = Path(__file__).resolve().parents[1] / "fixtures" / "kellai_http_server.py"
    ready = tmp_path / "gateway.json"
    provider = f"http://127.0.0.1:{platform.server_port}"
    env = {
        "PATH": os.defpath,
        "HOME": str(tmp_path),
        "PYTHONPATH": str(backend),
        "KELLAI_DATA_DIR": str(tmp_path / "kellai"),
        "KELLAI_CHANNEL_WORKER_ENABLED": "0",
        "KELLAI_DOUYIN_BASE_URL": provider,
        "KELLAI_PUBLIC_BASE_URL": "https://callback.example.test",
        "KELLAI_DOUYIN_SCOPES": "im.direct_message",
        "KELLAI_DOUYIN_STORAGE_KEY": os.urandom(32).hex(),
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


def test_two_services_confirm_original_delivery_once(live_gateway, platform, request):
    # Seed the approved plan only after the isolated recipient has its real local ID.
    _, run, step, context = request.getfixturevalue("approved")
    result = kellai.execute_kellai("send", dict(PARAMS), context)
    assert result.get("execution_state") == "pending", result
    receipt = result["provider_receipt"]
    assert receipt["provider_state"] == "accepted" and receipt["persisted"] is True
    assert receipt["task_id"] == run.run_id
    assert receipt["approval_id"] == run.metadata["approval_receipt"]["grant_id"]
    assert receipt["request_id"] == platform.message["content_attributes"]["kellai_request_id"]
    assert _observe(run, step, context, result)["code"] == "result_delivery_confirmation_pending"
    platform.message["status"] = "delivered"
    report = _observe(run, step, context, result)
    assert report["accepted"] is True, report
    evidence = report["checks"][0]["evidence"]
    assert evidence["provider_message_id"] == "91" and evidence["provider_source"] == "chatwoot_api"
    platform.message["content"] = "Other original"
    assert _observe(run, step, context, result)["accepted"] is False
    platform.message["content"] = PARAMS["content"]
    platform.message["content_attributes"]["kellai_request_id"] = "other-request"
    assert _observe(run, step, context, result)["accepted"] is False
    assert len(platform.writes) == 1


def test_douyin_official_adapter_waits_for_independent_delivery(
    live_gateway, platform, request, monkeypatch
):
    monkeypatch.setitem(PARAMS, "channel_type", "douyin")
    monkeypatch.setitem(PARAMS, "contact_id", "isolated-recipient")
    _, run, step, context = request.getfixturevalue("approved")
    result = kellai.execute_kellai("send", dict(PARAMS), context)
    assert result.get("execution_state") == "pending", result
    receipt = result["provider_receipt"]
    assert receipt["status"] == receipt["provider_state"] == "accepted"
    assert receipt["provider_message_id"] == "simulated-douyin-message-91"
    assert receipt["task_id"] == run.run_id
    assert receipt["approval_id"] == run.metadata["approval_receipt"]["grant_id"]
    for _ in range(2):
        report = _observe(run, step, context, result)
        assert report["code"] == "result_provider_message_unavailable"
        assert report["accepted"] is False
    assert len(platform.writes) == 1
    assert platform.writes[0]["to_user_id"] == "isolated-recipient"
    assert json.loads(platform.writes[0]["content"]) == {"text": PARAMS["content"]}


def stored_chatwoot_send(context, run, step):
    """Dispatch under a frozen contract and persist the untouched sending receipt."""
    from copy import deepcopy

    from app.application.agent_orchestrator.result_verification import (
        bind_execution_receipt,
        freeze_verification_contract,
    )
    from app.application.agent_orchestrator.run_models import ToolCall
    from app.application.agent_orchestrator.run_repository import get_agent_run_repository
    from app.application.agent_orchestrator.tool_spec import get_tool_action_spec

    call = ToolCall(
        tool_id=step.tool_id,
        action=step.action,
        params=deepcopy(step.params),
        step_id=step.step_id,
        node_id=step.node_id,
    )
    freeze_verification_contract(run, step, call, get_tool_action_spec("kellai", "send"), context)
    call.output = kellai.execute_kellai("send", dict(step.params), context)
    assert call.output["execution_state"] == "pending", call.output
    step.output = deepcopy(call.output)
    bind_execution_receipt(call)
    run.tool_calls = [call]
    get_agent_run_repository().save(run)


def test_life_owner_proves_original_reply_sender_and_can_revoke(
    live_gateway, platform, request, trusted_actor, monkeypatch
):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.application import kellai_binding_app_service as binding
    from app.db.models.tenant import Tenant
    from app.fastapi_routes.kellai_binding import router

    actor, run, step, context = request.getfixturevalue("approved")
    other = trusted_actor(tenant_id=actor.tenant_id)
    with actor.factory.begin() as db:
        db.add(Tenant(id=actor.tenant_id, code="owner-test", owner_user_id=actor.user_id))
    stored_chatwoot_send(context, run, step)
    app = FastAPI()
    app.include_router(router)
    headers = {"X-XCMAX-Client-Shell": "enterprise", "X-Kellai-Local-Pairing": "1", **actor.headers}
    base = "/api/kellai/binding/owner-contact"
    with TestClient(app, client=("127.0.0.1", 50000), headers=headers) as client:
        assert client.get(base).status_code == 409
        target = {"run_id": run.run_id, "step_id": step.step_id}
        assert (
            client.post(base + "/challenge", headers=other.headers, json=target).status_code == 403
        )

        def challenge():
            response = client.post(base + "/challenge", json=target)
            assert response.status_code == 200, response.text
            return response.json()["data"]

        def confirm(challenge):
            return client.post(
                base + "/confirm",
                json={"challenge_id": challenge["challenge_id"], "provider_id": 92},
            )

        old = challenge()
        current = challenge()
        reply = {
            "id": 92,
            "inbox_id": 11,
            "conversation_id": 28,
            "private": False,
            "message_type": 0,
            "sender": {"id": 42, "type": "contact"},
            "content_attributes": {"in_reply_to": 91},
            "content": old["reply_text"],
        }
        platform.replies.append(reply)
        assert confirm(old).status_code == 409
        assert confirm(current).status_code == 409
        reply["content"] = current["reply_text"]
        with monkeypatch.context() as clock:
            clock.setattr(
                "app.application.kellai_owner_contact.time", lambda: current["expires_at"] + 1
            )
            assert confirm(current).status_code == 409
        reply["content_attributes"]["in_reply_to"] = 999
        assert confirm(current).status_code == 409
        reply["content_attributes"]["in_reply_to"] = 91
        response = confirm(current)
        assert response.status_code == 200, response.text
        owner = response.json()["data"]
        assert owner["provider_contact_id"] == "42"
        assert owner["user_id"] == str(actor.user_id)
        assert owner["tenant_id"] == str(actor.tenant_id)
        assert owner["contact_id"] == step.params["contact_id"]
        assert owner["life_id"] and owner["owner_binding_id"]
        assert client.get(base).json()["data"] == owner
        assert confirm(current).status_code == 409
        with binding.current_owner_contact(context, owner):
            pass
        assert client.delete(base).status_code == 200
        with pytest.raises(binding.KellaiAuthorizationError):
            with binding.current_owner_contact(context, owner):
                pytest.fail("revoked owner cannot commit")
        current = challenge()
        reply["content"] = current["reply_text"]
        assert confirm(current).status_code == 200
        actor.pair()
        assert client.get(base).status_code == 409
        assert len(platform.writes) == 1
