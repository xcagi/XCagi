"""An optional GitHub activity read cannot erase a complete public issue snapshot."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from modstore_server import public_action_board as board
from modstore_server.public_action_board_api import router


def issue(number, *, bug=False, **extra):
    return {
        "number": number,
        "title": f"Public issue {number}",
        "state": "open",
        "labels": [{"name": "bug"}] if bug else [],
        "updated_at": "2026-12-09T10:00:00Z",
        **extra,
    }


def issue_page(page):
    if page == 1:
        return [issue(n, bug=n % 2 == 0) for n in range(1, 100)] + [issue(100, pull_request={})]
    return [issue(101, bug=True), issue(1)]


@pytest.fixture
def api(monkeypatch):
    monkeypatch.setattr(board, "_github_issue_lock", asyncio.Lock())
    monkeypatch.setattr(board, "_github_issue_cache", None)
    monkeypatch.setattr(board, "_github_issue_expires", 0.0)
    monkeypatch.setattr(board, "_github_issue_retry_at", 0.0)
    app = FastAPI()
    app.include_router(router)
    with TestClient(app) as client:
        yield client


@pytest.fixture
def upstream(monkeypatch):
    state = {"failure": "timeout", "stage": "all", "requests": []}

    def handle(request):
        query = dict(request.url.params)
        state["requests"].append(query)
        assert request.headers.get("Authorization") is None
        if query["state"] == state["stage"] and (
            state.get("fail_page") is None or query["page"] == str(state["fail_page"])
        ):
            if state.get("advance_time"):
                state["advance_time"]()
            failure = state["failure"]
            if failure == "timeout":
                raise httpx.ReadTimeout("synthetic delayed activity", request=request)
            if failure == "offline":
                raise httpx.ConnectError("synthetic connection failure", request=request)
            if failure == "invalid_json":
                return httpx.Response(200, content=b"{not-json")
            if failure == "invalid_shape":
                return httpx.Response(200, json={"message": "unavailable"})
            if isinstance(failure, int):
                return httpx.Response(failure)
            if failure == "limited":
                return httpx.Response(403, headers={"X-RateLimit-Remaining": "0"})
        if query["state"] == "open":
            if state.get("invalid_main"):
                return httpx.Response(200, json=[issue("not-an-issue-id")])
            return httpx.Response(200, json=issue_page(int(query["page"])))
        return httpx.Response(200, json=[issue(200, state="closed")])

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        board.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(
            **kwargs, transport=httpx.MockTransport(handle), trust_env=False
        ),
    )
    return state


def warm_cache(monkeypatch, *, age=1):
    previous = board._github_issue_projection([issue(999)], recent_rows=[issue(998)])
    previous["generated_at"] = "2026-12-09T09:00:00Z"
    previous["stale"] = False
    monkeypatch.setattr(board, "_github_issue_cache", previous)
    monkeypatch.setattr(board, "_github_issue_expires", time.monotonic() - age)
    return previous


def assert_complete(data):
    bugs = [row["number"] for row in data["breakpoints"]["items"]]
    goals = [row["number"] for row in data["goals"]["items"]]
    assert set(bugs) == {*range(2, 100, 2), 101}
    assert set(goals) == set(range(1, 100, 2))
    assert len(bugs) == len(goals) == 50
    assert data["breakpoints"]["summary"]["total"] == 50
    assert data["goals"]["summary"]["total"] == 50
    assert data["source"] == "github_issues"


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("failure", ["timeout", "offline", 429, 503, "limited"])
def test_recent_transient_failure_keeps_complete_fresh_lists_and_recovers(
    api, upstream, monkeypatch, failure, warm
):
    if warm:
        warm_cache(monkeypatch)
    upstream["failure"] = failure
    result = api.get("/api/public/action-board?source=github")
    assert result.status_code == 200
    assert result.json()["ok"] is True
    data = result.json()["data"]
    assert_complete(data)
    assert data["stale"] is False
    assert data["generated_at"] != "2026-12-09T09:00:00Z"
    assert data["trajectory"] == []
    assert data["trajectory_status"] == "unavailable"
    assert len(upstream["requests"]) == 3
    # Repeated clients share the bounded retry window, without fetching per client.
    assert api.get("/api/public/action-board?source=github").json()["data"] == data
    assert len(upstream["requests"]) == 3
    assert 0 < board._github_issue_expires - time.monotonic() <= board._GITHUB_ISSUE_CACHE_TTL
    upstream["failure"] = None
    monkeypatch.setattr(board, "_github_issue_expires", time.monotonic() - 1)
    recovered = api.get("/api/public/action-board?source=github").json()
    assert recovered["ok"] is True
    assert_complete(recovered["data"])
    assert recovered["data"]["trajectory_status"] == "available"
    assert recovered["data"]["trajectory"][0]["number"] == 200
    assert recovered["data"]["stale"] is False


@pytest.mark.parametrize("failure", [401, 403, 404, 410, "invalid_json", "invalid_shape"])
@pytest.mark.parametrize("stage", ["open", "all"])
def test_visibility_and_invalid_source_never_fall_back_to_valid_lists(
    api, upstream, monkeypatch, failure, stage
):
    warm_cache(monkeypatch)
    upstream.update(failure=failure, stage=stage)
    result = api.get("/api/public/action-board?source=github")
    assert result.json() == {"ok": False, "error": "github_issues_unavailable", "data": None}
    assert board._github_issue_cache is None
    assert board._github_issue_expires == 0
    assert board._github_issue_retry_at == 0


@pytest.mark.parametrize("age", [1, 1000])
def test_main_list_failure_keeps_only_an_unexpired_complete_old_snapshot(
    api, upstream, monkeypatch, age
):
    previous = warm_cache(monkeypatch, age=age)
    upstream.update(failure="timeout", stage="open")
    payload = api.get("/api/public/action-board?source=github").json()
    if age == 1:
        assert payload == {"ok": True, "data": {**previous, "stale": True}}
    else:
        assert payload == {"ok": False, "error": "github_issues_unavailable", "data": None}
    assert len(upstream["requests"]) == 1


@pytest.mark.parametrize("warm", [False, True])
def test_second_issue_page_failure_never_exposes_partial_lists(api, upstream, monkeypatch, warm):
    previous = warm_cache(monkeypatch) if warm else None
    upstream.update(stage="open", fail_page=2)
    result = api.get("/api/public/action-board?source=github").json()
    if previous is not None:
        assert result == {"ok": True, "data": {**previous, "stale": True}}
    else:
        assert result == {"ok": False, "error": "github_issues_unavailable", "data": None}
    assert [r["page"] for r in upstream["requests"]] == ["1", "2"]
    assert all(r["state"] == "open" for r in upstream["requests"])


def test_invalid_primary_metadata_is_rejected_before_optional_activity(api, upstream, monkeypatch):
    warm_cache(monkeypatch)
    upstream["invalid_main"] = True
    result = api.get("/api/public/action-board?source=github").json()
    assert result == {"ok": False, "error": "github_issues_unavailable", "data": None}
    assert board._github_issue_cache is None
    assert len(upstream["requests"]) == 1


def test_activity_wait_does_not_extend_the_original_snapshot_age(api, upstream, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(board, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    upstream["advance_time"] = lambda: clock.__setitem__(0, 1015.0)
    result = api.get("/api/public/action-board?source=github").json()
    assert result["ok"] is True
    assert_complete(result["data"])
    assert board._github_issue_expires == 1000.0 + board._GITHUB_ISSUE_CACHE_TTL
    clock[0] = 1000.0 + board._GITHUB_ISSUE_MAX_AGE + 1
    upstream.update(stage="open", advance_time=None)
    expired = api.get("/api/public/action-board?source=github").json()
    assert expired == {"ok": False, "error": "github_issues_unavailable", "data": None}
    assert board._github_issue_cache is None


def test_real_http_recent_timeout_keeps_same_query_complete_lists(api, monkeypatch, caplog):
    """Real socket I/O and real cancellation; scale only the shared 15s test budget."""
    release = threading.Event()
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            query = parse_qs(urlsplit(self.path).query)
            requests.append(query)
            assert self.headers.get("Authorization") is None
            if query["state"] == ["all"]:
                release.wait(3)
                return
            body = json.dumps(issue_page(int(query["page"][0]))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    serving = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01))
    serving.start()
    real_client = httpx.AsyncClient
    real_timeout = asyncio.timeout
    monkeypatch.setattr(
        board, "_GITHUB_ISSUES_URL", f"http://127.0.0.1:{server.server_port}/issues"
    )
    monkeypatch.setattr(
        board.httpx, "AsyncClient", lambda **kwargs: real_client(**kwargs, trust_env=False)
    )
    monkeypatch.setattr(
        board.asyncio, "timeout", lambda seconds: real_timeout(0.3 if seconds == 15.0 else seconds)
    )
    try:
        response = api.get("/api/public/action-board?source=github")
        assert response.status_code == 200
        assert response.json()["ok"] is True
        data = response.json()["data"]
        assert_complete(data)
        assert data["trajectory_status"] == "unavailable"
        assert data["trajectory"] == []
        assert data["stale"] is False
        assert [(r["state"][0], r["page"][0]) for r in requests] == [
            ("open", "1"),
            ("open", "2"),
            ("all", "1"),
        ]
        assert "stage=recent_updates error=TimeoutError" in caplog.text
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        serving.join(timeout=3)
        assert not serving.is_alive()
