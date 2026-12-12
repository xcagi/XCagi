"""Actual decoded bytes, one native request, and original uncertain-write receipts."""

import asyncio
import gzip
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.infrastructure.browser.runtime import MAX_ARTIFACT_BYTES, execute_browser_plan
from tests.fixtures.browser_runtime import browser_executable as browser_executable
from tests.fixtures.browser_runtime import playwright_runtime as playwright_runtime


@pytest.fixture
def response_site():
    state = {
        "mode": "plain",
        "size": 1024,
        "requests": [],
        "writes": 0,
        "started": threading.Event(),
        "closed": threading.Event(),
        "cookies": [],
    }

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args):
            pass

        def reply(self):
            if self.path == "/favicon.ico":
                self.send_response(204)
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                return
            if self.path == "/":
                body = (
                    b"<button id=\"write\" onclick=\"fetch('/submit',{method:'POST'})"
                    b".then(r=>r.text()).then(()=>document.querySelector('#state').textContent='done')\">Write</button>"
                    b'<p id="state">ready</p>'
                )
                mode = "plain"
            elif self.path == "/frames":
                body = (
                    b'<p id="state">parent</p><iframe id="a" src="/payload?a"></iframe>'
                    b'<iframe id="b" src="/payload?b"></iframe>'
                )
                mode = "plain"
            elif self.path == "/popup":
                relation = b' rel="opener"' if state.get("popup_opener") else b""
                body = (
                    b'<a id="open" target="_blank"'
                    + relation
                    + b' href="/payload?popup">Open</a><p id="state">parent</p>'
                )
                mode = "plain"
            elif self.path == "/popup-post":
                body = b'<form action="/submit" method="POST" target="_blank" rel="opener"><button id="open">Submit</button></form><p id="state">parent</p>'
                mode = "plain"
            elif self.path == "/double-popup":
                body = (
                    b'<button id="open" onclick="window.open(\'/payload?first\');'
                    b'window.open(\'/payload?second\')">Open</button><p id="state">parent</p>'
                )
                mode = "plain"
            else:
                prefix = b"<!doctype html><html><body>"
                suffix = b'<p id="state">complete</p></body></html>'
                mode = state["mode"]
                length = state["size"] - len(prefix) - len(suffix)
                fill = (
                    b"\xe4\xb8\xad" * (length // 3) + b" " * (length % 3)
                    if mode == "unicode_no_length"
                    else b" " * length
                )
                body = prefix + fill + suffix
                if self.path.startswith("/payload") and state.get("popup_script"):
                    body += state["popup_script"]
            encoded = gzip.compress(body) if mode == "gzip" else body
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Connection", "close")
            if self.path == "/popup":
                self.send_header("Set-Cookie", "fixture=original; Path=/")
            if mode == "gzip":
                self.send_header("Content-Encoding", "gzip")
            if mode == "chunked":
                self.send_header("Transfer-Encoding", "chunked")
            elif mode not in ("no_length", "unicode_no_length"):
                self.send_header(
                    "Content-Length", "invalid" if mode == "bad_length" else str(len(encoded))
                )
            self.end_headers()
            if self.path != "/":
                state["started"].set()
            try:
                for offset in range(0, len(encoded), 65536):
                    chunk = encoded[offset : offset + 65536]
                    if mode == "chunked":
                        self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                    else:
                        self.wfile.write(chunk)
                    self.wfile.flush()
                    if mode == "slow":
                        time.sleep(0.05)
                if mode == "chunked":
                    self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                self.close_connection = True
                state["closed"].set()

        def do_GET(self):
            state["requests"].append(("GET", self.path))
            state["cookies"].append((self.path, self.headers.get("Cookie", "")))
            self.reply()

        def do_POST(self):
            state["requests"].append(("POST", self.path))
            state["writes"] += 1
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if state["mode"] == "drop":
                self.connection.shutdown(socket.SHUT_RDWR)
                self.close_connection = True
                return
            self.reply()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def execute(origin, path, browser_executable, tmp_path, *, write=False, read_budget=15):
    return asyncio.run(
        execute_browser_plan(
            {
                "url": origin + path,
                "steps": [{"action": "click", "locator": {"selector": "#write"}}] if write else [],
                "verify": [
                    {
                        "kind": "text",
                        "locator": {"selector": "#state"},
                        "expected": "done" if write else "complete",
                    }
                ],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            deadline_monotonic=time.monotonic() + (6 if write else read_budget),
            executable_path=browser_executable,
            before_action=lambda: None,
        )
    )


@pytest.mark.parametrize("size", [1024, MAX_ARTIFACT_BYTES])
def test_native_small_and_exact_boundary_document_remain_readable(
    response_site, browser_executable, tmp_path, size
):
    origin, state = response_site
    state["size"] = size
    # Capacity acceptance uses the original browser tool caller's 120s budget,
    # including browser startup, transfer and parsing. The separate 1s deadline
    # and cancellation regressions retain their original short budgets.
    result = execute(origin, "/payload", browser_executable, tmp_path, read_budget=120)
    assert result["success"] and result["verified"], (
        f"error={result.get('error_code')} outcome={result.get('outcome')} "
        f"limits={result.get('response_body_limits')} "
        f"network={result.get('network_diagnostics')} request_count={len(state['requests'])}"
    )
    assert result["response_body_limits"]["max_decoded_read_bytes"] == size
    assert state["requests"].count(("GET", "/payload")) == 1
    assert state["writes"] == 0


@pytest.mark.parametrize(
    "mode", ["plain", "no_length", "gzip", "chunked", "bad_length", "unicode_no_length"]
)
def test_native_oversize_response_is_not_forwarded_or_retried(
    response_site, browser_executable, tmp_path, mode
):
    origin, state = response_site
    state.update(size=26 * 1024 * 1024, mode=mode)
    result = execute(origin, "/payload", browser_executable, tmp_path)
    assert not result["success"] and not result["verified"], result
    assert result["outcome"] == "failed" and not result["retryable"]
    limits = result["response_body_limits"]
    assert limits["max_read_chunk_bytes"] <= 65536
    assert limits["max_decoded_read_bytes"] <= MAX_ARTIFACT_BYTES + 1
    if mode in ("no_length", "gzip", "chunked", "unicode_no_length"):
        assert limits["max_decoded_read_bytes"] == MAX_ARTIFACT_BYTES + 1
        assert limits["rejected_responses"] == 1
    assert state["requests"].count(("GET", "/payload")) == 1
    assert state["writes"] == 0
    assert result["artifacts"] == []


@pytest.mark.parametrize("mode", ["gzip", "drop"])
def test_native_failure_after_one_real_post_keeps_unknown_write_receipt(
    response_site, browser_executable, tmp_path, mode
):
    origin, state = response_site
    state.update(size=26 * 1024 * 1024, mode=mode)
    result = execute(origin, "/", browser_executable, tmp_path, write=True)
    assert not result["success"] and not result["verified"], result
    assert result["outcome"] == "unknown" and result["reconciliation_required"]
    assert not result["retryable"]
    assert state["writes"] == 1
    assert state["requests"].count(("POST", "/submit")) == 1
    if mode == "gzip":
        assert result["response_body_limits"]["max_decoded_read_bytes"] == MAX_ARTIFACT_BYTES + 1


def test_native_stream_deadline_cannot_report_a_complete_document(
    response_site, browser_executable, tmp_path
):
    origin, state = response_site
    state.update(size=5 * 1024 * 1024, mode="slow")
    started = time.monotonic()
    result = asyncio.run(
        execute_browser_plan(
            {"url": origin + "/payload", "observe": True},
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=started + 1,
        )
    )
    assert not result["success"] and not result["verified"]
    assert result["outcome"] == "failed" and not result["retryable"]
    assert state["requests"].count(("GET", "/payload")) == 1
    assert state["writes"] == 0 and result["artifacts"] == []
    assert time.monotonic() - started < 10


def test_native_stream_cancellation_releases_the_original_connection(
    response_site, browser_executable, tmp_path
):
    origin, state = response_site
    state.update(size=5 * 1024 * 1024, mode="slow")

    async def cancel():
        task = asyncio.create_task(
            execute_browser_plan(
                {"url": origin + "/payload", "observe": True},
                artifact_dir=tmp_path,
                allowed_origins=frozenset({origin}),
                executable_path=browser_executable,
                deadline_monotonic=time.monotonic() + 20,
            )
        )
        try:
            assert await asyncio.to_thread(state["started"].wait, 5)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert await asyncio.to_thread(state["closed"].wait, 3)

    asyncio.run(cancel())
    assert state["requests"].count(("GET", "/payload")) == 1
    assert state["writes"] == 0
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("oversize", [False, True])
def test_native_two_frames_keep_independent_response_bounds(
    response_site, browser_executable, tmp_path, oversize
):
    origin, state = response_site
    if oversize:
        state.update(size=26 * 1024 * 1024, mode="gzip")
    result = asyncio.run(
        execute_browser_plan(
            {
                "url": origin + "/frames",
                "steps": [],
                "verify": [
                    {
                        "kind": "text",
                        "frame": "#" + name,
                        "locator": {"selector": "#state"},
                        "expected": "complete",
                    }
                    for name in ("a", "b")
                ],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + 7,
        )
    )
    assert result["success"] is (not oversize), result
    assert result["verified"] is (not oversize)
    if oversize:
        assert result["response_body_limits"]["max_decoded_read_bytes"] == MAX_ARTIFACT_BYTES + 1
        assert not result["retryable"]
    for name in ("a", "b"):
        assert state["requests"].count(("GET", "/payload?" + name)) <= 1
    assert state["writes"] == 0


@pytest.mark.parametrize("oversize", [False, True])
@pytest.mark.parametrize("opener", [False, True])
def test_native_declared_popup_first_response_is_bounded_and_keeps_original_cookie(
    response_site, browser_executable, tmp_path, oversize, opener
):
    origin, state = response_site
    state["popup_opener"] = opener
    if oversize:
        state.update(size=26 * 1024 * 1024, mode="gzip")
    result = asyncio.run(
        execute_browser_plan(
            {
                "url": origin + "/popup",
                "steps": [
                    {
                        "action": "click",
                        "locator": {"selector": "#open"},
                        "open_tab": "child",
                    }
                ],
                "verify": [
                    {
                        "kind": "text",
                        "tab": "child",
                        "locator": {"selector": "#state"},
                        "expected": "complete",
                    }
                ],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + 7,
            before_action=lambda: None,
        )
    )
    assert result["success"] is (not oversize), result
    if oversize:
        assert not result["verified"] and not result["retryable"]
        assert result["outcome"] == "unknown" and result["reconciliation_required"]
        assert result["response_body_limits"]["max_decoded_read_bytes"] == MAX_ARTIFACT_BYTES + 1
    assert state["requests"].count(("GET", "/payload?popup")) == 1
    assert ("/payload?popup", "fixture=original") in state["cookies"]
    assert state["writes"] == 0


def test_native_two_popups_cannot_share_one_declared_alias(
    response_site, browser_executable, tmp_path
):
    origin, state = response_site
    result = asyncio.run(
        execute_browser_plan(
            {
                "url": origin + "/double-popup",
                "steps": [
                    {
                        "action": "click",
                        "locator": {"selector": "#open"},
                        "open_tab": "child",
                    }
                ],
                "verify": [
                    {
                        "kind": "text",
                        "tab": "child",
                        "locator": {"selector": "#state"},
                        "expected": "complete",
                    }
                ],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + 7,
            before_action=lambda: None,
        )
    )
    assert not result["success"] and not result["verified"], result
    assert not result["retryable"] and state["writes"] == 0
    admitted = [path for method, path in state["requests"] if path.startswith("/payload?")]
    assert len(admitted) <= 1


@pytest.mark.parametrize("revoke_before_post", [False, True])
def test_native_initial_opener_popup_post_keeps_original_authority_and_unknown_receipt(
    response_site, browser_executable, tmp_path, revoke_before_post
):
    origin, state = response_site
    state.update(size=26 * 1024 * 1024, mode="gzip")
    checks = []

    def authority():
        checks.append(True)
        if revoke_before_post and len(checks) > 1:
            raise PermissionError("synthetic original authority withdrawn")

    result = asyncio.run(
        execute_browser_plan(
            {
                "url": origin + "/popup-post",
                "steps": [
                    {"action": "click", "locator": {"selector": "#open"}, "open_tab": "child"}
                ],
                "verify": [
                    {
                        "kind": "text",
                        "tab": "child",
                        "locator": {"selector": "#state"},
                        "expected": "complete",
                    }
                ],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + 7,
            before_action=authority,
        )
    )
    assert not result["success"] and not result["verified"] and not result["retryable"]
    assert result["outcome"] == "unknown" and result["reconciliation_required"]
    assert not result["artifacts"]
    assert len(checks) >= 2
    assert state["writes"] == int(not revoke_before_post)
    assert state["requests"].count(("POST", "/submit")) == int(not revoke_before_post)
    if not revoke_before_post:
        assert result["response_body_limits"]["max_decoded_read_bytes"] == MAX_ARTIFACT_BYTES + 1


def test_native_two_declared_popups_may_share_url_but_keep_distinct_targets(
    response_site, browser_executable, tmp_path
):
    origin, state = response_site
    state["popup_opener"] = True
    result = asyncio.run(
        execute_browser_plan(
            {
                "url": origin + "/popup",
                "steps": [
                    {"action": "click", "locator": {"selector": "#open"}, "open_tab": alias}
                    for alias in ("child1", "child2")
                ],
                "verify": [
                    {
                        "kind": "text",
                        "tab": alias,
                        "locator": {"selector": "#state"},
                        "expected": "complete",
                    }
                    for alias in ("child1", "child2")
                ],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + 7,
            before_action=lambda: None,
        )
    )
    assert result["success"] and result["verified"], result
    assert [step["opened_tab"] for step in result["steps"]] == ["child1", "child2"]
    assert state["requests"].count(("GET", "/payload?popup")) == 2
    assert state["writes"] == 0


@pytest.mark.parametrize("blocked_request", ["revoked_post", "outside_origin"])
def test_native_opener_first_document_script_still_uses_original_request_gate(
    response_site, browser_executable, tmp_path, blocked_request
):
    origin, state = response_site
    state["popup_opener"] = True
    if blocked_request == "revoked_post":
        state["popup_script"] = (
            b"<script>fetch('/forbidden',{method:'POST'}).catch(()=>{})</script>"
        )
    else:
        outside = origin.replace("127.0.0.1", "localhost") + "/forbidden"
        state["popup_script"] = ("<script>fetch('" + outside + "').catch(()=>{})</script>").encode()
    checks = []

    def authority():
        checks.append(True)
        if blocked_request == "revoked_post" and len(checks) > 1:
            raise PermissionError("synthetic authority withdrawn after original click")

    result = asyncio.run(
        execute_browser_plan(
            {
                "url": origin + "/popup",
                "steps": [
                    {"action": "click", "locator": {"selector": "#open"}, "open_tab": "child"}
                ],
                "verify": [
                    {
                        "kind": "text",
                        "tab": "child",
                        "locator": {"selector": "#state"},
                        "expected": "complete",
                    }
                ],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + 7,
            before_action=authority,
        )
    )
    assert not result["success"] and not result["verified"] and not result["retryable"], result
    assert result["outcome"] == "unknown" and result["reconciliation_required"]
    assert state["writes"] == 0
    assert all(path != "/forbidden" for method, path in state["requests"])
    assert state["requests"].count(("GET", "/payload?popup")) == 1
    if blocked_request == "revoked_post":
        assert len(checks) >= 2
