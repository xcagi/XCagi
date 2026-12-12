"""Sandboxed Chromium and an observable loopback website for browser acceptance suites."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
import shutil
import threading
import time
import traceback
from functools import wraps
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


@pytest.fixture(scope="module", autouse=True)
def playwright_runtime():
    try:
        runtime = importlib.import_module("playwright.async_api")
    except ImportError:
        if os.getenv("XCMAX_BROWSER_REQUIRE_REAL") == "1":
            pytest.fail("Required Playwright runtime is not installed")
        pytest.skip("Real Playwright runtime not installed; not acceptance evidence")

    from app.infrastructure.browser.response_stream import BoundedResponses
    from app.infrastructure.browser.target_session import TargetSessions

    def diagnose(original, stage):
        @wraps(original)
        async def observed(self, *args, **kwargs):
            try:
                return await original(self, *args, **kwargs)
            except Exception as error:
                print(
                    "BROWSER_STARTUP_FAILURE "
                    + json.dumps(
                        {
                            "stage": stage,
                            "exception_type": type(error).__name__,
                            "errno": error.errno if isinstance(error, OSError) else None,
                            "frames": [
                                [os.path.basename(frame.filename), frame.lineno, frame.name]
                                for frame in traceback.extract_tb(error.__traceback__)[-8:]
                            ],
                        }
                    ),
                    flush=True,
                )
                raise

        return observed

    # Diagnostic branch only: preserve the exception, timeout and original call.
    # Never print exception text, browser endpoints, paths, arguments or payloads.
    with pytest.MonkeyPatch.context() as patch:
        for cls, method, stage in (
            (runtime.BrowserType, "launch", "launch"),
            (runtime.Browser, "new_context", "new_context"),
            (BoundedResponses, "start", "response_start"),
            (TargetSessions, "start", "target_start"),
        ):
            patch.setattr(cls, method, diagnose(getattr(cls, method), stage))
        yield runtime


@pytest.fixture(scope="module")
def browser_executable(playwright_runtime):
    playwright = playwright_runtime
    executable = os.getenv("XCMAX_BROWSER_TEST_EXECUTABLE") or shutil.which("chromium")

    async def probe():
        async with playwright.async_playwright() as driver:
            browser = await driver.chromium.launch(
                executable_path=executable,
                headless=True,
                chromium_sandbox=True,
            )
            await browser.close()

    try:
        asyncio.run(probe())
    except playwright.Error:
        if os.getenv("XCMAX_BROWSER_REQUIRE_REAL") == "1":
            pytest.fail("Required real Chromium cannot start with its sandbox enabled")
        pytest.skip("Real Chromium unavailable in this environment; not acceptance evidence")
    return executable


@pytest.fixture
def website():
    state = {"submissions": [], "requests": [], "other": "", "submitted": threading.Event()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def send(self, body, *, status=200, content_type="text/html", headers=None):
            data = body if isinstance(body, bytes) else body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            state["requests"].append(self.path)
            if self.path in {"/confirm", "/confirm-twice", "/alert", "/no-confirm"}:
                prompt = {
                    "/confirm": "confirm('Record 42?')",
                    "/confirm-twice": "confirm('Record 42?') && confirm('Record 42?')",
                    "/alert": "alert('Record 42?')",
                    "/no-confirm": "false",
                }[self.path]
                return self.send(
                    '<button id="submit">Submit</button><p id="state">ready</p>'
                    '<script>document.querySelector("#submit").onclick = async () => {'
                    f"if ({prompt}) {{"
                    "await fetch('/submit',{method:'POST', body:'{}'});"
                    "document.querySelector('#state').textContent='saved'; } else {"
                    "document.querySelector('#state').textContent='dismissed'; } };</script>"
                )
            if self.path == "/many-observation-frames":
                return self.send('<iframe src="/observation-frame"></iframe>' * 16)
            if self.path == "/observation-frame":
                return self.send('<input value="private-frame-secret">')
            if self.path == "/long-observation":
                return self.send(
                    "<main>"
                    + ("<p>" + "y" * 65 + "</p>") * 450
                    + '<p>ORDER-42 Café</p><input aria-label="Token" value="synthetic-secret">'
                    "<p>synthetic-secret</p></main>",
                    content_type="text/html; charset=utf-8",
                )
            if self.path == "/work-orders":
                return self.send("""<button id="menu">Work orders</button>
                    <button hidden id="open">Open work list</button>
                    <table hidden id="list"><tr><td>WO-42</td><td id="status">Draft</td></tr></table>
                    <form hidden id="editor"><label>Status <input id="new-status"></label>
                    <button>Save work order</button></form><p id="receipt"></p>
                    <script>
                    const element = id => document.getElementById(id);
                    element('menu').onmouseenter = () => element('open').hidden = false;
                    element('open').onclick = () => element('list').hidden = false;
                    element('status').ondblclick = () => element('editor').hidden = false;
                    element('editor').onsubmit = async event => {
                        event.preventDefault();
                        const record = {order: 'WO-42', status: element('new-status').value};
                        await fetch('/submit', {method: 'POST', body: JSON.stringify(record)});
                        const saved = await (await fetch('/work-orders/WO-42')).json();
                        element('receipt').textContent = saved.order + ': ' + saved.status;
                    };
                    </script>""")
            if self.path == "/work-orders/WO-42":
                record = next(
                    (row for row in reversed(state["submissions"]) if row.get("order") == "WO-42"),
                    None,
                )
                return self.send(
                    json.dumps(record),
                    status=200 if record else 404,
                    content_type="application/json",
                )
            if self.path == "/chooser":
                return self.send("""<button id="attach">Attach</button><p id="state">ready</p>
                    <script>document.querySelector('#attach').onclick = () => {
                      const input = document.createElement('input');
                      input.type = 'file';
                      input.onchange = async () => {
                        const f = input.files[0];
                        const response = await fetch('/chooser-file', {
                          method:'POST', headers:{'X-File-Name':f.name}, body:f});
                        document.querySelector('#state').textContent = await response.text();
                      };
                      document.body.append(input);
                      input.click();
                    };</script>""")
            if self.path == "/status-redirect":
                return self.send("", status=302, headers={"Location": "/status-404"})
            if self.path in {"/status-200", "/status-404", "/status-500"}:
                return self.send(
                    """<button onclick="fetch('/submit',{method:'POST',body:'{}'})">Save</button>""",
                    status=int(self.path[-3:]),
                )
            if self.path == "/redirect":
                return self.send(
                    "", status=302, headers={"Location": state["other"] + "/forbidden"}
                )
            if self.path == "/tab-parent":
                return self.send(
                    '<a target="_blank" rel="opener" href="/tab-child">Open child</a>',
                    headers={"Set-Cookie": "tenant=alice; Path=/"},
                )
            if self.path == "/tab-child":
                return self.send(
                    '<p id="child">child tab</p><p id="session">'
                    + self.headers.get("Cookie", "empty")
                    + '</p><label>Child value <input id="value"></label>'
                )
            if self.path == "/login/start":
                return self.send(
                    "",
                    status=302,
                    headers={"Location": "continue", "Set-Cookie": "tenant=alice; Path=/"},
                )
            if self.path == "/login/continue":
                return self.send("", status=307, headers={"Location": "/cookies/read"})
            if self.path in {"/empty-query?old=1", "/empty-query?old=2"}:
                location = "?" if self.path.endswith("=1") else "/empty-query?"
                return self.send("", status=302, headers={"Location": location})
            if self.path in {"/empty-query", "/empty-query?"}:
                return self.send('<p id="state">query cleared</p>')
            if self.path == "/redirect-loop":
                return self.send("", status=301, headers={"Location": "/redirect-loop"})
            if self.path.startswith("/redirect-limit/"):
                hop = int(self.path.rsplit("/", 1)[1])
                return self.send("", status=302, headers={"Location": f"/redirect-limit/{hop + 1}"})
            if self.path == "/post-navigation":
                return self.send(
                    '<form method="post" action="/redirect-after-write">'
                    '<button type="submit">Save</button></form>'
                )
            if self.path == "/redirect-chain":
                return self.send("", status=302, headers={"Location": "/redirect"})
            if self.path == "/external":
                return self.send(f'<script src="{state["other"]}/forbidden"></script><p>ready</p>')
            if self.path == "/observe-post":
                return self.send("""<p>ready</p><script>
                fetch('/submit',{method:'POST',body:'{}'}).catch(()=>{});
                </script>""")
            if self.path == "/cookies/set":
                return self.send(
                    '<p id="state">stored</p>', headers={"Set-Cookie": "tenant=alice; Path=/"}
                )
            if self.path == "/cookies/read":
                return self.send(f'<p id="state">{self.headers.get("Cookie", "empty")}</p>')
            if self.path == "/report":
                body = json.dumps(state["submissions"][-1]).encode()
                return self.send(
                    body,
                    content_type="application/json",
                    headers={
                        "Content-Disposition": 'attachment; filename="../../report.json"',
                    },
                )
            if self.path == "/single-action-downloads":
                return self.send("""
                    <button id="one" onclick="exportFiles(false)">One</button>
                    <button id="two" onclick="exportFiles(true)">Two</button>
                    <p id="count">0</p>
                    <script>
                    let clicks = 0;
                    function emit(name, content) {
                        const link = document.createElement("a");
                        link.href = URL.createObjectURL(new Blob([content], {type: "text/plain"}));
                        link.download = name;
                        document.body.append(link);
                        link.click();
                        link.remove();
                    }
                    function exportFiles(multiple) {
                        clicks++;
                        emit("a.txt", "one");
                        if (multiple) emit("b.txt", "two");
                        setTimeout(() => document.getElementById("count").textContent = clicks, 300);
                    }
                    </script>
                """)
            if self.path == "/named-downloads":
                return self.send(
                    '<p id="ready">ready</p><a href="/named-a" download>Report A</a>'
                    '<a href="/named-b" download>Report B</a>'
                )
            if self.path.partition("?")[0] in {"/named-a", "/named-b"}:
                name = (
                    "report-a.txt" if self.path.partition("?")[0] == "/named-a" else "report-b.txt"
                )
                return self.send(
                    b"same report",
                    content_type="text/plain",
                    headers={"Content-Disposition": f'attachment; filename="{name}"'},
                )
            if self.path == "/duplicate":
                return self.send("<button>Submit</button><button>Submit</button>")
            if self.path == "/prefilled":
                return self.send("""<label>API token <input value="token-secret-123"></label>
                    <label>Notes <textarea>textarea-secret-one\ntextarea-secret-two</textarea></label>
                    <div contenteditable="true" aria-label="Rich notes">
                        <p>rich-secret-one</p><strong>rich-secret-two</strong>
                    </div>
                    <select aria-label="Profile"><option value="profile-secret" selected>
                        private-profile-name</option></select>
                    <p>public page description</p><button>Continue</button>""")
            if self.path == "/privacy-limit":
                return self.send('<input value="over-limit-secret">' * 501)
            if self.path == "/embedded-private-form":
                return self.send("""<!doctype html><body style="margin:0;background:white">
                    <input value="top-level-secret" style="position:absolute;left:40px;top:20px;
                        width:320px;height:24px;box-sizing:border-box;border:0">
                    <iframe id="private-frame" title="Private form" src="/prefilled"
                        style="position:absolute;left:40px;top:60px;width:320px;height:140px;
                        border:0"></iframe></body>""")
            self.send("""<!doctype html><html><body>
                <label>Name <input id="name"></label>
                <label for="plan">Plan</label><select id="plan">
                    <option value="normal">Normal</option><option value="pro">Pro</option></select>
                <label>Accept <input id="terms" type="checkbox"></label>
                <label>Evidence <input id="upload" type="file"></label><p id="filename"></p>
                <label>Command <input id="command"></label><p id="key"></p>
                <button id="submit">Submit</button><p id="receipt"></p>
                <a href="/report" download>Download report</a>
                <script>
                document.querySelector('#upload').onchange = e => {
                    document.querySelector('#filename').textContent = e.target.files[0].name;
                };
                document.querySelector('#command').onkeydown = e => {
                    document.querySelector('#key').textContent = e.key;
                };
                document.querySelector('#submit').onclick = async () => {
                    const body = {name: document.querySelector('#name').value,
                        plan: document.querySelector('#plan').value,
                        accepted: document.querySelector('#terms').checked,
                        filename: document.querySelector('#filename').textContent};
                    const response = await fetch('/submit', {method:'POST', body:JSON.stringify(body)});
                    const receipt = await response.json();
                    document.querySelector('#receipt').textContent = receipt.id + ':' + body.name;
                    const saved = document.createElement('input');
                    saved.type = 'checkbox';
                    saved.disabled = true;
                    saved.checked = receipt.accepted;
                    saved.setAttribute('aria-label', 'Recorded selection');
                    document.querySelector('#receipt').append(saved);
                };
                </script></body></html>""")

        def do_POST(self):
            state["requests"].append(self.path)
            if self.path == "/chooser-file":
                import hashlib

                data = self.rfile.read(int(self.headers["Content-Length"]))
                state["submissions"].append(
                    (self.headers["X-File-Name"], hashlib.sha256(data).hexdigest())
                )
                return self.send("received", content_type="text/plain")
            if self.path == "/redirect-after-write":
                self.rfile.read(int(self.headers["Content-Length"]))
                state["submissions"].append("saved")
                return self.send("", status=307, headers={"Location": "/duplicate-write"})
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["submissions"].append(body)
            state["submitted"].set()
            self.send(
                json.dumps(
                    {
                        "id": f"receipt-{len(state['submissions'])}",
                        "accepted": body.get("accepted"),
                    }
                ),
                content_type="application/json",
            )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def text_check(selector, expected):
    return {"kind": "text", "locator": {"selector": selector}, "expected": expected}


def run(plan, tmp_path, origin, executable, seconds=10, *, additional_origins=()):
    from app.infrastructure.browser.runtime import execute_browser_plan

    result = asyncio.run(
        execute_browser_plan(
            plan,
            artifact_dir=tmp_path,
            allowed_origins=frozenset((origin, *additional_origins)),
            executable_path=executable,
            deadline_monotonic=time.monotonic() + seconds,
        )
    )
    if not result["success"]:
        # Synthetic fixtures only: preserve the failing action instead of pytest's
        # abbreviated dictionary repr, without exposing production exception text.
        print(json.dumps(result, indent=2))
    return result


def computer_observation(origin, executable):
    from app.desktop_automation.computer_browser import PlaywrightComputer

    result = PlaywrightComputer((origin,), executable_path=executable).execute(
        [{"action": "navigate", "url": origin + "/prefilled"}],
        {
            "kind": "visible",
            "target": {"role": "button", "name": "Continue"},
            "expected": True,
        },
        lambda: False,
    )
    assert result["success"] and result["verified"], json.dumps(
        {key: result.get(key) for key in ("status", "error_code", "message", "steps_completed")},
        ensure_ascii=False,
    )
    return result["observation"]


def resource_worker(control, start, deadline, origin, executable, artifact_dir):
    import resource

    import psutil

    from app.application.agent_orchestrator.tool_process import _worker_start
    from app.infrastructure.browser.runtime import execute_browser_plan

    inherited_as = resource.getrlimit(resource.RLIMIT_AS)
    sandbox_checked = False

    def check_sandbox_launch():
        nonlocal sandbox_checked
        browser_arguments = []
        for child in psutil.Process().children(recursive=True):
            try:
                arguments = child.cmdline()
            except psutil.NoSuchProcess:
                continue
            if "--remote-debugging-pipe" in arguments:
                browser_arguments.append(arguments)
        assert browser_arguments and all("--no-sandbox" not in args for args in browser_arguments)
        sandbox_checked = True

    try:
        if not _worker_start(control, start, deadline, monitored_memory=True):
            return
        limits = {
            name: resource.getrlimit(getattr(resource, name))[0]
            for name in ("RLIMIT_CPU", "RLIMIT_AS", "RLIMIT_NOFILE")
        }
        result = asyncio.run(
            execute_browser_plan(
                {
                    "url": origin,
                    "steps": [
                        {"action": "fill", "locator": {"label": "Name"}, "value": "Limited"},
                        {"action": "click", "locator": {"selector": "#submit"}},
                    ],
                    "verify": [text_check("#receipt", "receipt-1:Limited")],
                },
                artifact_dir=artifact_dir,
                allowed_origins=frozenset({origin}),
                executable_path=executable,
                deadline_monotonic=deadline,
                before_action=check_sandbox_launch,
            )
        )
        (artifact_dir / "resource-result.json").write_text(
            json.dumps(
                {
                    "limits": limits,
                    "inherited_as": inherited_as,
                    "chromium_sandbox_checked": sandbox_checked,
                    "result": result,
                }
            ),
            encoding="utf-8",
        )
        control.send_bytes(b"d")
        # Preserve ancestry until the same production parent supervisor reaps it.
        start.clear()
        start.wait()
    finally:
        control.close()
