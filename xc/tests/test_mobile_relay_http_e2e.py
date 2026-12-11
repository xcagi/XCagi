from __future__ import annotations

import json
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock
from urllib.parse import urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app.utils.operational_errors import BOUNDARY_ERRORS
from tests.fixtures.backend_ci_isolation import trusted_actor as trusted_actor


def test_renewal_native_tcp_host_sessions_and_original_desktop_client(
    monkeypatch, tmp_path, trusted_actor
):
    """Real TCP, original registrar/auth/SQL; isolated endpoint and no task worker."""
    import socket
    import threading
    import time

    import uvicorn

    from app.db.models.user import Session as HostSession
    from app.fastapi_routes import mobile_api_extensions as ext
    from app.services import mobile_relay_desktop_client as desktop
    from app.services import mobile_relay_service as relay

    owner = trusted_actor(tenant_id=71)
    outsider = trusted_actor(tenant_id=72)

    @contextmanager
    def database():
        with owner.factory.begin() as db:
            yield db

    monkeypatch.setattr(relay, "get_db", database)
    with database() as db:
        for actor in (owner, outsider):
            db.get(HostSession, actor.session_row_id).account_kind = "enterprise"
    monkeypatch.setattr("app.utils.resilience.rate_limiter._rate_limiters", {})
    monkeypatch.setattr(desktop, "_CONFIG_FILE", tmp_path / "desktop-binding.json")
    monkeypatch.setattr(desktop, "_LEGACY_CONFIG_FILE", tmp_path / "absent-legacy.json")
    monkeypatch.setattr(desktop, "_LEGACY_MIGRATION_DONE", True)
    # Pairing acceptance does not start a background task execution worker.
    monkeypatch.setattr(desktop, "start_desktop_relay_poller", lambda: True)
    application = FastAPI()
    application.include_router(ext.extension_router, prefix="/api/mobile/v1")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(128)
    first_port = listener.getsockname()[1]
    ipv6_same_port = socket.socket(socket.AF_INET6)
    ipv6_same_port.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    ipv6_same_port.bind(("::1", first_port))
    ipv6_same_port.listen(128)
    ipv6_new_port = socket.socket(socket.AF_INET6)
    ipv6_new_port.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
    ipv6_new_port.bind(("::1", 0))
    ipv6_new_port.listen(128)
    second_port = ipv6_new_port.getsockname()[1]
    listeners = [listener, ipv6_same_port, ipv6_new_port]
    base_url = f"http://127.0.0.1:{first_port}"
    monkeypatch.setattr(desktop, "_relay_base_url", lambda: base_url)
    server = uvicorn.Server(uvicorn.Config(application, log_level="error", access_log=False))
    worker = threading.Thread(target=lambda: server.run(sockets=listeners), daemon=True)
    worker.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started and worker.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert server.started
        first = desktop.register_desktop_relay(host="127.0.0.1", port=first_port)
        assert first is not None
        original_config = desktop._read_config()
        relay_id = first["relay_id"]
        with httpx.Client(base_url=base_url, headers=owner.headers, trust_env=False) as phone:
            bound = phone.post("/api/mobile/v1/relay/mobile/bind-account", json={
                "relay_id": relay_id, "pairing_code": first["pairing_code"],
            })
            assert bound.status_code == 200, bound.text

            def listed():
                response = phone.get("/api/mobile/v1/relay/mobile/desktops")
                assert response.status_code == 200, response.text
                return next(row for row in response.json()["data"]["items"] if row["relay_id"] == relay_id)

            assert listed()["local_base_url"] == base_url
            for host, port, expected in (
                ("::1", first_port, f"http://[::1]:{first_port}"),
                ("::1", second_port, f"http://[::1]:{second_port}"),
                ("0.0.0.0", second_port, ""),
                ("127.0.0.1", first_port, base_url),
                ("127.0.0.1", first_port, base_url),
            ):
                renewed = desktop.register_desktop_relay(host=host, port=port)
                assert renewed and renewed["relay_id"] == relay_id
                current = desktop._read_config()
                assert current["desktop_token"] == original_config["desktop_token"]
                assert current["e2ee_private_key"] == original_config["e2ee_private_key"]
                projection = listed()
                assert projection["local_base_url"] == expected
                assert projection["public_key"] == original_config["e2ee_public_key"]
                assert projection["status"] == "paired"
                if expected:
                    # Follow the independently read endpoint over real TCP;
                    # both address families serve the original authenticated API.
                    connected = phone.get(expected + "/api/mobile/v1/relay/mobile/desktops")
                    assert connected.status_code == 200
                    assert any(row["relay_id"] == relay_id for row in connected.json()["data"]["items"])
            credentials = {"relay_id": relay_id, "desktop_token": original_config["desktop_token"]}
            before = listed()
            old_client = phone.post("/api/mobile/v1/relay/desktop/renew", json=credentials)
            assert old_client.status_code == 200
            assert listed() == before
            denied = phone.post("/api/mobile/v1/relay/desktop/renew", json={
                **credentials, "desktop_token": "wrong-native-synthetic-token",
                "local_endpoint": {"host": "127.0.0.3", "port": 17504},
            })
            assert denied.status_code == 404
            assert listed() == before
        with httpx.Client(base_url=base_url, headers=outsider.headers, trust_env=False) as other:
            response = other.get("/api/mobile/v1/relay/mobile/desktops")
            assert response.status_code == 200 and response.json()["data"]["items"] == []
        with httpx.Client(base_url=base_url, trust_env=False) as anonymous:
            assert anonymous.get("/api/mobile/v1/relay/mobile/desktops").status_code == 401
    finally:
        server.should_exit = True
        worker.join(timeout=10)
        for connection in listeners:
            connection.close()
        assert not worker.is_alive()
from tests.test_services.test_mobile_relay_e2ee_enforcement import relay_e2ee as relay_e2ee


@pytest.mark.parametrize(
    "fault", ["before-commit", "after-commit", "cancelled", "expired", "revoked", "changed-scope"]
)
def test_mobile_server_desktop_codex_relay_http_round_trip(monkeypatch, tmp_path, fault):
    from app.application.desktop_relay import e2ee
    from app.fastapi_routes import mobile_api
    from app.fastapi_routes import mobile_api_extensions as ext
    from app.services import mobile_relay_service as relay

    monkeypatch.setattr("app.utils.resilience.rate_limiter._rate_limiters", {})
    notify = Mock()
    monkeypatch.setattr("app.domain.shared_services.mobile_push.notify_user", notify)
    engine = create_engine(f"sqlite:///{tmp_path / 'relay-http.db'}")
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    @contextmanager
    def test_db():
        db = session_factory()
        try:
            yield db
            db.commit()
        except BOUNDARY_ERRORS:
            db.rollback()
            raise
        finally:
            db.close()

    monkeypatch.setattr(relay, "get_db", test_db)
    app = FastAPI()
    app.include_router(ext.extension_router, prefix="/api/mobile/v1")
    mobile_user = SimpleNamespace(
        id=7,
        username="admin",
        display_name="管理员",
        role="admin",
        is_active=True,
        account_id="account-7",
        tenant_id="tenant-a",
    )
    app.dependency_overrides[ext.get_mobile_user] = lambda: mobile_user
    monkeypatch.setattr(
        "app.fastapi_routes.mobile_extensions.routes_relay.mobile_presence_scope",
        lambda request, user: f"admin:{user.tenant_id}",
    )
    client = TestClient(app, client=("127.0.0.1", 50000))

    private_key = e2ee.generate_private_key_b64()
    public_key = e2ee.public_key_b64(private_key)
    invalid_port_response = client.post(
        "/api/mobile/v1/relay/desktop/register",
        json={
            "label": "invalid port", "device_id": "invalid-port",
            "capabilities": {"host": "192.0.2.5", "port": "bad"},
        },
    )
    assert invalid_port_response.status_code == 400
    registered_response = client.post(
        "/api/mobile/v1/relay/desktop/register",
        json={
            "label": "真实桌面执行端",
            "device_id": "desktop-1",
            "public_key": public_key,
            "relay_base_url": "https://relay.example.test/api",
            "capabilities": {
                "codex": True,
                "codex_cli": True,
                "host": "192.168.1.8",
                "port": 17500,
            },
        },
    )
    assert registered_response.status_code == 200
    registered = registered_response.json()["data"]

    malformed_response = client.post(
        "/api/mobile/v1/relay/mobile/bind-account", json={"pairing_code": "123"}
    )
    assert malformed_response.status_code == 400

    missing_code_response = client.post(
        "/api/mobile/v1/relay/mobile/bind-account",
        json={"relay_id": registered["relay_id"]},
    )
    assert missing_code_response.status_code == 400

    with monkeypatch.context() as limiter_patch:
        limiter_patch.setattr(
            "app.utils.resilience.rate_limiter.check_rate_limit",
            lambda *args: {"allowed": False},
        )
        throttled_response = client.post(
            "/api/mobile/v1/relay/mobile/bind-account",
            json={"pairing_code": registered["pairing_code"]},
        )
    assert throttled_response.status_code == 429

    invalid_response = client.post(
        "/api/mobile/v1/relay/mobile/bind-account",
        json={"relay_id": registered["relay_id"], "pairing_code": "000000"},
    )
    assert invalid_response.status_code == 404

    confirm_response = client.post(
        "/api/mobile/v1/relay/mobile/bind-account",
        json={"pairing_code": registered["pairing_code"]},
    )
    assert confirm_response.status_code == 200
    binding = confirm_response.json()["data"]
    assert binding["account_id"] == "account-7"
    assert binding["tenant_id"] == "tenant-a"
    assert binding["auth_mode"] == "retain_active_session"
    assert "session_token" not in binding
    assert binding["relay_base_url"] == "https://relay.example.test/api/"
    assert binding["local_base_url"] == "http://192.168.1.8:17500"
    assert binding["paired_at"]

    repeated_response = client.post(
        "/api/mobile/v1/relay/mobile/bind-account",
        json={"relay_id": registered["relay_id"], "pairing_code": registered["pairing_code"]},
    )
    assert repeated_response.status_code == 200

    wrong_renewal = client.post(
        "/api/mobile/v1/relay/desktop/renew",
        json={"relay_id": registered["relay_id"], "desktop_token": "wrong-token-value-123"},
    )
    assert wrong_renewal.status_code == 404
    renewed_response = client.post(
        "/api/mobile/v1/relay/desktop/renew",
        json={
            "relay_id": registered["relay_id"],
            "desktop_token": registered["desktop_token"],
        },
    )
    assert renewed_response.status_code == 200
    renewed = renewed_response.json()["data"]
    assert renewed["relay_id"] == registered["relay_id"]
    assert renewed["pairing_code"] != registered["pairing_code"]
    stale_response = client.post(
        "/api/mobile/v1/relay/mobile/bind-account",
        json={"relay_id": registered["relay_id"], "pairing_code": registered["pairing_code"]},
    )
    assert stale_response.status_code == 404
    assert (
        client.post(
            "/api/mobile/v1/relay/mobile/bind-account",
            json={"relay_id": registered["relay_id"], "pairing_code": renewed["pairing_code"]},
        ).status_code
        == 200
    )

    mobile_user.id = 8
    other_account_response = client.post(
        "/api/mobile/v1/relay/mobile/bind-account",
        json={"pairing_code": registered["pairing_code"]},
    )
    assert other_account_response.status_code == 404
    mobile_user.id = 7

    def listed_desktop():
        response = client.get("/api/mobile/v1/relay/mobile/desktops")
        assert response.status_code == 200
        return next(
            item for item in response.json()["data"]["items"]
            if item["relay_id"] == registered["relay_id"]
        )

    assert listed_desktop()["local_base_url"] == "http://192.168.1.8:17500"
    renew_url = "/api/mobile/v1/relay/desktop/renew"
    credentials = {"relay_id": registered["relay_id"], "desktop_token": registered["desktop_token"]}
    for endpoint, expected in [
        ({"host": "192.168.1.9", "port": 17500}, "http://192.168.1.9:17500"),
        ({"host": "192.168.1.9", "port": 17501}, "http://192.168.1.9:17501"),
        ({"host": "0.0.0.0", "port": 17501}, ""),
        ({"host": "192.168.1.9", "port": 17501}, "http://192.168.1.9:17501"),
    ]:
        result = client.post(renew_url, json={**credentials, "local_endpoint": endpoint})
        assert result.status_code == 200
        assert result.json()["data"]["relay_id"] == registered["relay_id"]
        projected = listed_desktop()
        assert projected["local_base_url"] == expected
        assert projected["capabilities"]["codex"] is True
        assert projected["public_key"] == public_key
        assert projected["status"] == "paired"

    before = listed_desktop()
    assert client.post(renew_url, json={**credentials, "local_endpoint": {
        "host": "https://evil.local", "port": 17501,
    }}).status_code == 400
    assert client.post(renew_url, json={**credentials, "local_endpoint": {
        "host": "192.168.1.9", "port": 65536,
    }}).status_code == 422
    assert client.post(renew_url, json={**credentials, "desktop_token": "wrong-token-value-123",
        "local_endpoint": {"host": "192.168.1.20", "port": 17502},
    }).status_code == 404
    assert listed_desktop() == before

    heartbeat = client.post(
        "/api/mobile/v1/relay/desktop/poll",
        json={
            "relay_id": registered["relay_id"],
            "desktop_token": registered["desktop_token"],
        },
    )
    assert heartbeat.status_code == 200
    envelope, phone_key, _ = e2ee.seal_payload({"message": "Synthetic request"}, public_key)
    create_response = client.post(
        "/api/mobile/v1/relay/tasks",
        json={
            "relay_id": registered["relay_id"],
            "kind": "codex.invoke",
            "payload": envelope,
            "client_request_id": "http-round-trip",
        },
    )
    assert create_response.status_code == 200
    task = create_response.json()["data"]["task"]
    assert task["status"] == "queued"

    poll_response = client.post(
        "/api/mobile/v1/relay/desktop/poll",
        json={
            "relay_id": registered["relay_id"],
            "desktop_token": registered["desktop_token"],
            "max_tasks": 5,
        },
    )
    assert poll_response.status_code == 200
    assert poll_response.json()["data"]["tasks"][0]["status"] == "running"

    for success_status in ("completed", "done"):
        rejected = client.post(
            f"/api/mobile/v1/relay/desktop/tasks/{task['task_id']}/complete",
            json={
                "relay_id": registered["relay_id"],
                "desktop_token": registered["desktop_token"],
                "status": success_status,
                "result": {"e2ee_error": True},
            },
        )
        assert rejected.status_code == 400
        readback = client.get(f"/api/mobile/v1/relay/tasks/{task['task_id']}")
        assert readback.status_code == 200
        persisted = readback.json()["data"]["task"]
        assert persisted["status"] == "running"
        assert not persisted["completed_at"]
        assert not persisted["result"]
        notify.assert_not_called()

    from app.application.desktop_relay.polling import RelayTaskDelivery
    from app.domain.shared_services import mobile_relay_desktop_client as host

    config_path = tmp_path / "desktop.json"
    monkeypatch.setattr(host, "_CONFIG_FILE", config_path)
    base_url = registered["relay_base_url"]
    host._write_config({**registered, "e2ee_private_key": private_key})
    worker = Mock(return_value={"answer": "Synthetic completion"})
    monkeypatch.setattr(host, "_execute_task", worker)
    submissions = []

    def post(url, *, json):
        path = "/api/mobile/v1/" + urlsplit(url).path.split("/api/mobile/v1/", 1)[1]
        if path.endswith("/complete"):
            submissions.append(json["result"])
            if len(submissions) == 1:
                if fault != "after-commit":
                    return httpx.Response(503, request=httpx.Request("POST", url))
                committed = client.post(path, json=json)
                assert committed.status_code == 200
                raise httpx.ReadError("response lost", request=httpx.Request("POST", url))
        remote = client.post(path, json=json)
        return httpx.Response(
            remote.status_code,
            content=remote.content,
            headers=remote.headers,
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(
        host, "_relay_http_client", lambda _: nullcontext(SimpleNamespace(post=post))
    )
    claim = poll_response.json()["data"]["tasks"][0]
    host._delivery.complete(claim, registered["relay_id"], registered["desktop_token"], base_url)
    (sealed_result,) = submissions
    pending = host._read_config()["pending_result_receipts"][task["task_id"]]
    assert pending["result"] == sealed_result
    assert "Synthetic completion" not in config_path.read_text()
    assert (
        e2ee.open_result(sealed_result, phone_key, public_key)["answer"] == "Synthetic completion"
    )
    # Drop the delivery instance. The new poller has only the on-disk binding and receipt.
    recovered = RelayTaskDelivery(host._delivery.ports, host.logger)
    if fault == "revoked":
        with engine.begin() as db:
            db.execute(text("UPDATE mobile_relay_desktops SET desktop_token_hash='revoked'"))
    if fault == "changed-scope":
        with engine.begin() as db:
            db.execute(text("UPDATE mobile_relay_desktops SET presence_scope='admin:other'"))
    if fault == "cancelled":
        with engine.begin() as db:
            db.execute(
                text("UPDATE mobile_relay_tasks SET status='cancelled' WHERE task_id=:task"),
                {"task": task["task_id"]},
            )
    if fault == "expired":
        config = host._read_config()
        config["pending_result_receipts"][task["task_id"]]["created_at"] = 1
        host._write_config(config)
    recovered.poll_once()
    recovered.poll_once()
    stopped = {
        "changed-scope": "binding_unavailable",
        "revoked": "binding_unavailable",
        "expired": "expired",
        "cancelled": "receipt_mismatch",
    }
    if fault in stopped:
        state = host._read_config()["pending_result_receipts"][task["task_id"]]
        assert state["state"] == stopped[fault]
        if fault == "cancelled":
            assert state["result"] == sealed_result
        else:
            assert "result" not in state
        assert len(submissions) == (2 if fault in {"cancelled", "changed-scope"} else 1)
        with engine.connect() as db:
            status = db.scalar(
                text("SELECT status FROM mobile_relay_tasks WHERE task_id=:task"),
                {"task": task["task_id"]},
            )
        assert status == ("cancelled" if fault == "cancelled" else "running")
        worker.assert_called_once()
        return
    assert submissions == [sealed_result, sealed_result]
    assert host._read_config()["pending_result_receipts"] == {}
    worker.assert_called_once()
    with engine.connect() as db:
        stored = db.execute(
            text("SELECT status, result_json FROM mobile_relay_tasks WHERE task_id=:task"),
            {"task": task["task_id"]},
        ).one()

    assert stored.status == "completed" and json.loads(stored.result_json) == sealed_result
    notify.assert_called_once()
    assert notify.call_args.args == (7,)
    assert notify.call_args.kwargs["data"]["task_id"] == task["task_id"]
    assert notify.call_args.kwargs["data"]["task_status"] == "completed"

    status_response = client.get(f"/api/mobile/v1/relay/tasks/{task['task_id']}")
    assert status_response.status_code == 200
    final_task = status_response.json()["data"]["task"]
    assert final_task["status"] == "completed"
    assert final_task["result"] == sealed_result
    assert "Synthetic completion" not in status_response.text


def test_paired_relay_git_writes_require_a_typed_request_and_original_branch(
    tmp_path, monkeypatch, relay_e2ee
):
    import subprocess

    from app.application import relay_workspace
    from app.application.desktop_relay import e2ee
    from app.domain.shared_services import mobile_relay_desktop_client as host
    from app.fastapi_routes import mobile_api_extensions as routes
    from tests.test_services.test_mobile_relay_e2ee_enforcement import _paired_with_public_key

    def git(*args):
        return subprocess.run(
            ["git", *map(str, args)], capture_output=True, check=True, text=True
        ).stdout.strip()

    origin, work = tmp_path / "bare.git", tmp_path / "checkout"
    git("init", "--bare", origin)
    git("init", "--initial-branch=main", work)
    git("-C", work, "config", "user.name", "Relay fixture")
    git("-C", work, "config", "user.email", "fixture@example.test")
    git("-C", work, "commit", "--allow-empty", "-m", "base")
    git("-C", work, "remote", "add", "origin", origin)
    git("-C", work, "push", "origin", "main")
    branch = "feature/topic"
    git("-C", work, "switch", "-c", branch)
    (work / "feature.py").write_text("value = 42\n", encoding="utf-8")
    git("-C", work, "add", "feature.py")
    git("-C", work, "commit", "-m", "feature")
    git("-C", work, "push", "origin", branch)
    git("-C", work, "switch", "main")
    monkeypatch.setattr(relay_workspace, "_inferred_xcmax_repo_root", lambda: str(work))
    monkeypatch.setenv("XCMAX_GIT_MERGE_BASE", "main")
    monkeypatch.delenv("XCMAX_CLAUDE_VERIFY_CMD", raising=False)

    from app.security.mobile_jwt import issue_mobile_tokens

    desktop = _paired_with_public_key(relay_e2ee, user_id=7, presence_scope="admin:test")
    worker = {"relay_id": desktop["relay_id"], "desktop_token": desktop["desktop_token"]}
    app = FastAPI()
    app.include_router(routes.extension_router, prefix="/api/mobile/v1")
    actor = SimpleNamespace(
        id=7, username="fixture", role="admin", is_active=True, account_id="test", tenant_id="test"
    )
    app.dependency_overrides[routes.get_mobile_user] = lambda: actor
    tokens = issue_mobile_tokens(user_id=7, session_id="git-relay-test", account_kind="admin")
    client = TestClient(app, client=("127.0.0.1", 50000),
                        headers={"Authorization": "Bearer " + tokens["access_token"]})
    endpoint = "/api/mobile/v1/relay"
    dispatch = Mock(wraps=host.handle_git_op)
    monkeypatch.setattr(host, "handle_git_op", dispatch)

    def post(path, payload):
        response = client.post(endpoint + path, json=payload)
        assert response.status_code == 200, response.text
        return response.json()["data"]

    def run(key, kind, fields, expected_status, expected_op=None):
        fields = {"context": {"source": "mobile_chat", "client_surface": "mobile"}, **fields}
        envelope, phone_key, _ = e2ee.seal_payload(fields, desktop["public_key"])
        request = {
            "kind": kind,
            "payload": envelope,
            "relay_id": desktop["relay_id"],
            "client_request_id": key,
        }
        original = post("/tasks", request)["task"]
        [claim] = post("/desktop/poll", worker)["tasks"]
        assert claim["task_id"] == original["task_id"]
        payload, shared = e2ee.open_envelope(claim["payload"], desktop["private_key"])
        dispatch.reset_mock()
        result = host._execute_task({**claim, "payload": payload})
        if expected_op:
            assert dispatch.call_count == 1
            assert dispatch.call_args.args[0] == expected_op
        else:
            dispatch.assert_not_called()
        status = result.pop("_relay_status", "completed" if result.get("ok") else "failed")
        assert status == expected_status, result
        sealed = e2ee.seal_result(result, shared, ref=envelope["ref"])
        post(
            f"/desktop/tasks/{claim['task_id']}/complete",
            {**worker, "status": status, "result": sealed},
        )
        readback = client.get(f"{endpoint}/tasks/{claim['task_id']}").json()["data"]["task"]
        assert readback["status"] == expected_status
        assert e2ee.open_result(readback["result"], phone_key, desktop["public_key"]) == result
        assert post("/tasks", request)["task"]["task_id"] == claim["task_id"]
        assert post("/desktop/poll", worker)["tasks"] == []
        return result

    def remote_refs():
        return git("--git-dir", origin, "show-ref", "--heads")

    before = remote_refs()
    for idx, (kind, fields, status, op) in enumerate(
        [
            (
                "codex.invoke",
                {"message": "不要合并分支 feature/topic，只查看改动", "branch": branch},
                "completed",
                "git.diff",
            ),
            (
                "codex.invoke",
                {"message": 'Explain "git merge feature/topic" without running it'},
                "blocked",
                None,
            ),
            (
                "trae.invoke",
                {"message": "假设丢弃当前分支会怎样？", "branch": branch},
                "blocked",
                None,
            ),
            (
                "claude.invoke",
                {"message": "read only", "op": "git.merge", "branch": branch},
                "blocked",
                None,
            ),
            ("git.merge", {"branch": branch, "message": "do not merge"}, "blocked", None),
            ("git.discard", {"branch": branch, "op": "git.diff"}, "blocked", None),
            ("git.merge", {"source_branch": branch}, "blocked", None),
            (
                "git.diff",
                {"branch": branch, "message": "merge or discard?"},
                "completed",
                "git.diff",
            ),
            ("git.merge", {"branch": branch, "target_branch": "not-main"}, "blocked", "git.merge"),
        ]
    ):
        run(f"intent-read-{idx}", kind, fields, status, op)
        assert remote_refs() == before
        assert git("-C", work, "rev-parse", branch) in before
    run("intent-confirmed-merge", "git.merge", {"branch": branch}, "completed", "git.merge")
    assert git("--git-dir", origin, "show", "main:feature.py") == "value = 42"
    assert remote_refs() != before
    run("intent-confirmed-discard", "git.discard", {"branch": branch}, "completed", "git.discard")
    assert (
        git("--git-dir", origin, "for-each-ref", "--format=%(refname)", "refs/heads")
        == "refs/heads/main"
    )
