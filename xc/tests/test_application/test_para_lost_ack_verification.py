"""Exercise the public SQL run and read back a real loopback worker's file result."""

import hashlib
import json
import threading
from copy import deepcopy
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote

import pytest

from app.application.agent_orchestrator import AgentOrchestrator
from app.application.agent_orchestrator.resume_transaction import retry_and_enqueue
from app.application.agent_orchestrator.verification_recovery import (
    VerificationRecoveryError,
    reconcile_pending_verifications,
    reverify_run,
    verification_can_finalize,
)
from app.application.codex_super_employee_service import CodexSuperEmployeeService
from app.application.super_employee import canonical
from app.db.models.user import Session as UserSession
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor
from tests.test_application.test_super_employee_canonical import core as core
from tests.test_application.test_super_employee_canonical_para import approve_queued


@pytest.fixture
def peer(tmp_path):
    source = tmp_path / "order-summary.txt"
    source.write_text("order 31\nquantity 10\n", encoding="utf-8")
    receipts = tmp_path / "originals"
    receipts.mkdir()
    posts = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, body):
            content = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_POST(self):
            if self.path != "/api/tasks":
                return self.reply(404, {})
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            key = body.pop("client_request_id")
            digest = hashlib.sha256(
                json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            ).hexdigest()
            path = receipts / hashlib.sha256(key.encode()).hexdigest()
            if path.exists():
                return self.reply(409, {"error": "already submitted"})
            posts.append(key)
            record = {
                "task": {
                    "id": "task-original",
                    "status": "completed",
                    "result": {"sha256": hashlib.sha256(source.read_bytes()).hexdigest()},
                },
                "subtask": {
                    "id": f"sub-{len(posts)}",
                    "task_id": "task-original",
                    "device_id": body["device_id"],
                },
                "request": {"client_request_id": key, "payload_sha256": digest},
            }
            path.write_text(json.dumps(record))
            if len(posts) == self.server.lose_ack:
                self.close_connection = True
                return
            self.reply(200, record)

        def do_GET(self):
            if self.path == "/api/health":
                return self.reply(200, {"task_request_recovery_version": 1})
            if self.path == "/api/devices":
                return self.reply(
                    200,
                    {
                        "devices": [
                            {
                                "id": f"device-{i}",
                                "name": f"Worker {i}",
                                "status": "online",
                                "devTool": "codex",
                                "tools": [{"toolName": "codex", "status": "idle"}],
                            }
                            for i in range(self.server.devices)
                        ]
                    },
                )
            if not self.server.available or not posts:
                return self.reply(404, {})
            if self.path == "/api/tasks/task-original":
                path = receipts / hashlib.sha256(posts[-1].encode()).hexdigest()
                task = json.loads(path.read_text())["task"]
                if self.server.fault == "remote_task":
                    task["id"] = "other-task"
                if self.server.fault in {"running", "failed"}:
                    task["status"] = self.server.fault
                return self.reply(200, {"task": task})
            prefix = "/api/tasks/by-request/"
            if self.path.startswith(prefix):
                key = unquote(self.path[len(prefix) :])
                path = receipts / hashlib.sha256(key.encode()).hexdigest()
                if path.exists():
                    record = json.loads(path.read_text())
                    fault = self.server.fault
                    if fault in {"payload_sha256", "client_request_id"}:
                        record["request"][fault] = "unrelated"
                    if fault in {"task_id", "device_id"}:
                        record["subtask"][fault] = "unrelated"
                    return self.reply(200, record)
            self.reply(404, {})

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as httpd:
        httpd.available = False
        httpd.fault = None
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            yield httpd, posts, source, receipts
        finally:
            httpd.shutdown()
            thread.join()


@pytest.mark.parametrize(
    ("devices", "lost_index", "poll_first"), [(1, 1, True), (2, 2, False), (2, 1, False)]
)
def test_original_worker_receipt_requires_matching_final_ack(
    core, peer, monkeypatch, tmp_path, devices, lost_index, poll_first
):
    server, posts, source, receipts = peer
    server.devices, server.lose_ack = devices, lost_index
    monkeypatch.setenv(
        "XCMAX_CODEX_SUPER_EMPLOYEE_PARA_API_URL", f"http://127.0.0.1:{server.server_port}"
    )
    monkeypatch.setenv("XCMAX_CODEX_SUPER_EMPLOYEE_PARA_TOKEN", "local-test-worker")
    monkeypatch.setenv("XCMAX_CODEX_SUPER_EMPLOYEE_DISPATCH_MODE", "para")

    def service():
        return CodexSuperEmployeeService(storage_root=tmp_path / "outbox")

    monkeypatch.setattr(canonical, "external_service", lambda tool: service())
    request_id = f"approved-lost-ack-{devices}-{lost_index}"
    context = dict(
        core.context, mode="code", request_id=request_id, para_tier=devices, force_cli_direct=False
    )
    denied = service().invoke(
        user_id=core.actor.user_id,
        message="Calculate the file digest",
        context={"request_id": request_id},
    )
    assert denied["error_code"] == "super_employee_identity_required" and not posts
    admitted = service().invoke(
        user_id=core.actor.user_id, message="Calculate the file digest", context=context
    )
    assert admitted["execution_state"] == "waiting_approval" and not posts
    run = approve_queued(core, admitted)
    assert len(posts) == lost_index
    assert run.status == "blocked" and run.tool_calls[0].status == "failed"
    frozen = run.tool_calls[0].output
    assert frozen["external_receipt"]["dispatch"]["status"] == "dispatch_unknown"
    assert (
        service().read_dispatch_receipt(
            user_id=core.actor.user_id + 1, request_id=request_id, task_id=""
        )
        is None
    )

    def recheck():
        return reverify_run(
            core.repo, run.run_id, runtime_context=context, require_stopped_queue=True
        )

    server.available = True
    if lost_index < devices:
        with pytest.raises(VerificationRecoveryError) as rejected:
            recheck()
        assert rejected.value.code == "verification_receipt_not_observable"
        assert len(posts) == lost_index and not verification_can_finalize(core.repo.get(run.run_id))
        return
    for fault in (
        "client_request_id",
        "payload_sha256",
        "device_id",
        "task_id",
        "remote_task",
        "running",
        "failed",
    ):
        server.fault = fault
        observed = recheck()
        assert not observed.metadata["verification"]["accepted"], fault
        assert not verification_can_finalize(observed)
        assert observed.tool_calls[0].output == frozen
    server.fault = None
    with core.actor.factory.begin() as db:
        row = db.get(UserSession, core.actor.session_row_id)
        expiry = row.expires_at
        row.expires_at = expiry - timedelta(days=400)
    assert not recheck().metadata["verification"]["accepted"]
    with core.actor.factory.begin() as db:
        db.get(UserSession, core.actor.session_row_id).expires_at = expiry
    if poll_first:
        projected = service().read_dispatch_receipt(
            user_id=core.actor.user_id, request_id=request_id, task_id=""
        )
        assert projected["dispatch"]["task_id"] == "task-original"
        # An old scheduler may have permanently parked this very failure before
        # the source could be observed. The normal bounded SQL scan must find it.
        old = core.repo.get(run.run_id)
        parked = deepcopy(old)
        parked.metadata["verification_recovery"] = {
            "status": "not_recoverable",
            "reason_code": "verification_receipt_not_observable",
            "attempt": 1,
            "lease_until": 0,
            "next_attempt_at": 0,
        }
        assert core.repo.save_if_unchanged(parked, old)
        assert reconcile_pending_verifications(repository=core.repo, limit=10) == 1
        queued = core.repo.get(run.run_id)
        assert queued.status == "queued" and queued.metadata["verification"]["accepted"]
    else:
        verified = recheck()
        assert verified.metadata["verification"]["accepted"] and verification_can_finalize(verified)
        queued = retry_and_enqueue(
            core.repo, run_id=run.run_id, principal_id=str(core.actor.user_id), runtime_context={}
        )
    finished = AgentOrchestrator(repository=core.repo).execute_dispatched_run(queued.run_id)
    assert finished.status == "completed"
    assert finished.tool_calls[0].status == "failed" and finished.tool_calls[0].output == frozen
    assert len(finished.tool_calls) == finished.steps[0].attempt_count == 1
    public = service().invoke(
        user_id=core.actor.user_id, message="Calculate the file digest", context=context
    )
    assert public["success"] and public["run_id"] == finished.run_id
    assert public["dispatch"]["task_id"] == "task-original"
    assert public["dispatch"]["accepted"] and not public["dispatch"]["reconciliation_required"]
    assert len(public["dispatch"]["devices"]) == devices
    assert public["execution_receipt"] == frozen
    expected_digest = hashlib.sha256(source.read_bytes()).hexdigest()
    assert len(posts) == len(list(receipts.iterdir())) == devices
    assert all(
        json.loads(path.read_text())["task"]["result"]["sha256"] == expected_digest
        for path in receipts.iterdir()
    )
