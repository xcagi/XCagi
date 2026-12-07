"""Real Chromium contracts; CI must set XCMAX_BROWSER_REQUIRE_REAL=1.

No fake page or locator can satisfy these tests: receipts are counted by HTTP,
downloads are inspected on disk, and a second origin detects leaked requests.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib
import io
import json
import multiprocessing
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.infrastructure.browser.runtime import execute_browser_plan


@pytest.fixture(scope="module", autouse=True)
def playwright_runtime():
    try:
        return importlib.import_module("playwright.async_api")
    except ImportError:
        if os.getenv("XCMAX_BROWSER_REQUIRE_REAL") == "1":
            pytest.fail("Required Playwright runtime is not installed")
        pytest.skip("Real Playwright runtime not installed; not acceptance evidence")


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
                    f'if ({prompt}) {{'
                    "await fetch('/submit',{method:'POST', body:'{}'});"
                    "document.querySelector('#state').textContent='saved'; } else {"
                    "document.querySelector('#state').textContent='dismissed'; } };</script>"
                )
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
            if self.path == "/named-downloads":
                return self.send(
                    '<p id="ready">ready</p><a href="/named-a" download>Report A</a>'
                    '<a href="/named-b" download>Report B</a>'
                )
            if self.path in {"/named-a", "/named-b"}:
                name = "report-a.txt" if self.path == "/named-a" else "report-b.txt"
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
                };
                </script></body></html>""")

        def do_POST(self):
            state["requests"].append(self.path)
            if self.path == "/redirect-after-write":
                self.rfile.read(int(self.headers["Content-Length"]))
                state["submissions"].append("saved")
                return self.send("", status=307, headers={"Location": "/duplicate-write"})
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            state["submissions"].append(body)
            state["submitted"].set()
            self.send(
                json.dumps({"id": f"receipt-{len(state['submissions'])}"}),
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


def run(plan, tmp_path, origin, executable, seconds=10, *, additional_origins=()):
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


def text_check(selector, expected):
    return {"kind": "text", "locator": {"selector": selector}, "expected": expected}


@pytest.mark.parametrize(
    "plan,code",
    [
        ({"url": "http://localhost", "steps": []}, "invalid_browser_plan"),
        ({"url": "file:///etc/passwd", "observe": True}, "browser_policy_denied"),
        ({"url": "data:text/html,secret", "observe": True}, "browser_policy_denied"),
        ({"url": "http://localhost.evil", "observe": True}, "browser_policy_denied"),
        ({"url": "http://user:password@localhost", "observe": True}, "browser_policy_denied"),
        (
            {
                "url": "http://localhost",
                "observe": True,
                "steps": [{"action": "click", "locator": {"text": "Submit"}}],
            },
            "invalid_browser_plan",
        ),
        (
            {
                "url": "http://localhost",
                "verify": [text_check("p", "ok")],
                "steps": [
                    {"action": "upload", "locator": {"selector": "input"}, "files": ["/etc/passwd"]}
                ],
            },
            "invalid_browser_plan",
        ),
    ],
)
def test_rejected_before_browser_launch(plan, code, tmp_path):
    result = run(plan, tmp_path, "http://localhost", None)
    assert result["error_code"] == code
    assert result["outcome"] == "failed"
    assert not result["success"] and not result["verified"]


def test_form_receipt_upload_and_durable_download(website, browser_executable, tmp_path):
    origin, state = website
    result = run(
        {
            "url": origin,
            "screenshot": True,
            "steps": [
                {"action": "fill", "locator": {"label": "Name"}, "value": "Alice"},
                {"action": "select", "locator": {"label": "Plan"}, "value": "pro"},
                {"action": "check", "locator": {"label": "Accept"}, "value": True},
                {
                    "action": "upload",
                    "locator": {"label": "Evidence"},
                    "files": [
                        {"name": "proof.txt", "mime_type": "text/plain", "buffer": b"evidence"},
                    ],
                },
                {"action": "press", "locator": {"label": "Command"}, "value": "Enter"},
                {
                    "action": "click",
                    "locator": {"role": "button", "name": "Submit"},
                    "verify": [text_check("#receipt", "receipt-1:Alice")],
                },
                {"action": "download", "locator": {"role": "link", "name": "Download report"}},
            ],
            "verify": [
                text_check("#receipt", "receipt-1:Alice"),
                text_check("#key", "Enter"),
                {"kind": "value", "locator": {"label": "Name"}, "expected": "Alice"},
                {"kind": "visible", "locator": {"selector": "#receipt"}, "expected": "true"},
            ],
        },
        tmp_path,
        origin,
        browser_executable,
    )
    assert result["success"] and result["verified"], result
    assert result["outcome"] == "succeeded"
    assert state["submissions"] == [
        {"name": "Alice", "plan": "pro", "accepted": True, "filename": "proof.txt"}
    ]
    assert len(result["steps"]) == 7
    assert all(step["status"] == "completed" for step in result["steps"])
    download = next(item for item in result["artifacts"] if item["name"].endswith(".json"))
    path = Path(download["path"])
    assert path.parent == tmp_path
    assert json.loads(path.read_bytes()) == state["submissions"][0]
    assert hashlib.sha256(path.read_bytes()).hexdigest() == download["sha256"]
    assert any(item["mime_type"] == "image/png" for item in result["artifacts"])


def test_download_events_keep_names_without_reusing_physical_paths(
    website, browser_executable, tmp_path
):
    origin, _ = website
    result = run(
        {
            "url": origin + "/named-downloads",
            "steps": [
                {"action": "download", "locator": {"role": "link", "name": "Report A"}},
                {"action": "download", "locator": {"role": "link", "name": "Report B"}},
            ],
            "verify": [text_check("#ready", "ready")],
        },
        tmp_path,
        origin,
        browser_executable,
    )
    assert result["success"], result
    first, second = result["artifacts"]
    assert first["download"] == {"step_index": 0, "tab": "main", "display_name": "report-a.txt"}
    assert second["download"] == {"step_index": 1, "tab": "main", "display_name": "report-b.txt"}
    assert first["path"] != second["path"]
    assert all(Path(item["path"]).parent == tmp_path for item in (first, second))
    assert all(item["name"].startswith("download-") for item in (first, second))
    assert Path(first["path"]).read_bytes() == Path(second["path"]).read_bytes() == b"same report"
    assert first["sha256"] == second["sha256"]


@pytest.mark.parametrize(
    "kind,clear", [("value", True), ("value", False), ("text", True), ("text", False)]
)
def test_explicit_empty_requires_actual_browser_observation(
    kind, clear, website, browser_executable, tmp_path
):
    from app.domain.browser_contract import BrowserExecute

    origin, _ = website
    selector = "#name" if kind == "value" else ("#receipt" if clear else "#submit")
    steps = [{"action": "fill", "locator": {"selector": "#name"}, "value": "Before"}]
    if clear and kind == "value":
        steps.append({"action": "fill", "locator": {"selector": "#name"}, "value": ""})
    plan = BrowserExecute.model_validate(
        {
            "url": origin,
            "steps": steps,
            "verify": [{"kind": kind, "locator": {"selector": selector}, "expected": ""}],
        }
    ).model_dump(exclude_none=True)
    reply = run(plan, tmp_path, origin, browser_executable, seconds=5)
    assert reply["success"] is clear
    if clear:
        check = reply["verification"][0]
        assert check["status"] == "passed" and check["observed_sha256"] == check["expected_sha256"]
    else:
        assert not reply["verified"] and not reply["retryable"] and reply["reconciliation_required"]
        assert reply["error_code"] in {"browser_timeout", "browser_verification_failed"}


def test_failed_postcondition_is_uncertain_and_never_replays(website, browser_executable, tmp_path):
    origin, state = website
    result = run(
        {
            "url": origin,
            "steps": [
                {"action": "click", "locator": {"role": "button", "name": "Submit"}},
            ],
            "verify": [text_check("#receipt", "wrong-receipt")],
        },
        tmp_path,
        origin,
        browser_executable,
        seconds=3,
    )
    assert len(state["submissions"]) == 1
    assert not result["success"] and not result["verified"]
    assert result["outcome"] == "unknown" and result["reconciliation_required"]
    assert not result["retryable"]


def test_context_isolation_between_runs(website, browser_executable, tmp_path):
    origin, _ = website
    first = run(
        {"url": origin + "/cookies/set", "verify": [text_check("#state", "stored")]},
        tmp_path / "a",
        origin,
        browser_executable,
    )
    second = run(
        {"url": origin + "/cookies/read", "verify": [text_check("#state", "empty")]},
        tmp_path / "b",
        origin,
        browser_executable,
    )
    assert first["verified"] and second["verified"], (first, second)


@pytest.mark.parametrize("adapter", ["agent", "computer"])
def test_screenshot_masks_embedded_frame_rectangle(website, browser_executable, tmp_path, adapter):
    from PIL import Image

    origin, _ = website
    plan = {
        "url": origin + "/embedded-private-form",
        "screenshot": True,
        "verify": [
            {
                "kind": "value",
                "frame": "#private-frame",
                "locator": {"label": "API token"},
                "expected": "token-secret-123",
            }
        ],
    }
    if adapter == "computer":
        from app.desktop_automation.computer_browser import PlaywrightComputer

        result = PlaywrightComputer((origin,), executable_path=browser_executable).execute(
            [{"action": "navigate", "url": plan["url"]}],
            {"kind": "url", "expected": plan["url"]},
            lambda: False,
        )
        assert result["success"] and result["verified"], result
        content = base64.b64decode(result["observation"]["data_url"].split(",", 1)[1])
        source = io.BytesIO(content)
    else:
        result = run(plan, tmp_path, origin, browser_executable)
        assert result["success"] and result["verified"], result
        screenshot = next(item for item in result["artifacts"] if item["mime_type"] == "image/png")
        source = screenshot["path"]
    with Image.open(source) as image:
        pixels = image.convert("RGB")
        # Fixed CSS rectangles are fully covered, including all child-frame content.
        for rectangle in ((40, 20, 360, 44), (40, 60, 360, 200)):
            if adapter == "computer":
                # JPEG can ring at mask edges; inspect the interior color bounds.
                left, top, right, bottom = rectangle
                bounds = pixels.crop((left + 4, top + 4, right - 4, bottom - 4)).getextrema()
                assert bounds[0][0] > 220 and bounds[1][1] < 40 and bounds[2][0] > 220
            else:
                crop = pixels.crop(rectangle)
                assert crop.getcolors(maxcolors=2) == [(crop.width * crop.height, (255, 0, 255))]
        assert all(channel >= 250 for channel in pixels.getpixel((20, 80)))


def _computer_observation(origin, executable):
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


def _browser_resource_worker(control, start, deadline, origin, executable, artifact_dir):
    import resource

    import psutil

    from app.application.agent_orchestrator.tool_process import _worker_start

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


def test_browser_executes_under_default_tool_worker_resource_limits(
    website, browser_executable, tmp_path, monkeypatch
):
    from app.application.agent_orchestrator.tool_process import _WorkerProcessSupervisor

    origin, state = website
    # Exercise production defaults regardless of a developer shell's overrides.
    for key in (
        "XCAGI_TOOL_SANDBOX",
        "XCAGI_TOOL_CPU_SECONDS",
        "XCAGI_TOOL_MEMORY_MB",
        "XCAGI_TOOL_MAX_FILES",
    ):
        monkeypatch.delenv(key, raising=False)
    deadline = time.monotonic() + 20
    context = multiprocessing.get_context("spawn")
    control, sender = context.Pipe(duplex=False)
    start = context.Event()
    process = context.Process(
        target=_browser_resource_worker,
        args=(sender, start, deadline, origin, browser_executable, tmp_path),
    )
    budget = 2048 * 1024 * 1024
    supervisor = _WorkerProcessSupervisor(process, memory_limit_bytes=budget)
    try:
        with supervisor:
            sender.close()
            assert supervisor.wait_ack(control, b"r", deadline) == (True, False)
            guard = supervisor.memory_guard
            assert guard is not None and guard.limit_bytes == budget
            root_process = guard.processes[guard.root_identity]
            supervisor.release(start)
            assert supervisor.wait_ack(control, b"d", deadline) == (True, False)
            receipt = json.loads((tmp_path / "resource-result.json").read_text())
            print(json.dumps(receipt, indent=2))
            assert receipt["limits"]["RLIMIT_CPU"] == 60
            assert receipt["limits"]["RLIMIT_NOFILE"] == 256
            assert receipt["limits"]["RLIMIT_AS"] == receipt["inherited_as"][0]
            assert receipt["chromium_sandbox_checked"]
            supervisor.check()
            assert 0 < guard.peak_bytes <= budget
    finally:
        control.close()
        sender.close()
    assert supervisor.clean and not root_process.is_running()
    receipt["supervision"] = {
        "tree_rss_budget_bytes": budget,
        "observed_peak_rss_bytes": guard.peak_bytes,
        "cleanup_verified": supervisor.clean,
    }
    (tmp_path / "resource-result.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    result = receipt["result"]
    assert result["success"] and result["verified"], result
    assert len(state["submissions"]) == 1 and state["submissions"][0]["name"] == "Limited"


@pytest.mark.parametrize(
    "adapter,path",
    [
        ("agent", "/redirect"),
        ("agent", "/external"),
        ("agent", "/observe-post"),
        ("computer", "/redirect"),
        ("agent", "/redirect-both-origins"),
        ("computer", "/redirect-both-origins"),
        ("agent", "/redirect-chain"),
        ("computer", "/redirect-chain"),
        ("computer", "/external"),
    ],
)
def test_network_policy_covers_redirect_resources_and_observation_writes(
    adapter,
    path,
    website,
    browser_executable,
    tmp_path,
):
    origin, state = website
    # The second origin has a reachable server; a denied request must never reach it.
    foreign_requests = []

    class Foreign(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            foreign_requests.append(self.path)
            self.send_response(200)
            self.end_headers()

    foreign = ThreadingHTTPServer(("127.0.0.1", 0), Foreign)
    thread = threading.Thread(target=foreign.serve_forever, daemon=True)
    thread.start()
    try:
        state["other"] = f"http://127.0.0.1:{foreign.server_port}"
        # Visiting two sites independently does not authorize cross-site sign-in handoff.
        additional = (state["other"],) if path == "/redirect-both-origins" else ()
        if additional:
            path = "/redirect"
        if adapter == "computer":
            from app.desktop_automation.computer_browser import PlaywrightComputer

            result = PlaywrightComputer(
                (origin, *additional), executable_path=browser_executable
            ).execute(
                [{"action": "navigate", "url": origin + path}],
                {"kind": "url", "expected": origin + path},
                lambda: False,
            )
            assert result["error_code"] in {"computer_redirect_blocked", "computer_origin_denied"}
        else:
            result = run(
                {"url": origin + path, "observe": True},
                tmp_path,
                origin,
                browser_executable,
                additional_origins=additional,
            )
            assert result["error_code"] == "browser_policy_denied"
        assert not result["success"]
        assert not foreign_requests and not state["submissions"]
    finally:
        foreign.shutdown()
        foreign.server_close()
        thread.join(timeout=2)


def test_timeout_stops_following_actions(website, browser_executable, tmp_path):
    origin, state = website
    result = run(
        {
            "url": origin,
            "steps": [
                {"action": "click", "locator": {"selector": "#missing"}},
                {"action": "click", "locator": {"selector": "#submit"}},
            ],
            "verify": [text_check("#receipt", "receipt-1:")],
        },
        tmp_path,
        origin,
        browser_executable,
        seconds=3,
    )
    assert result["error_code"] == "browser_timeout"
    assert result["outcome"] == "unknown"
    assert len(result["steps"]) == 1 and not state["submissions"]


def test_step_verification_prevents_following_write(website, browser_executable, tmp_path):
    origin, state = website
    result = run(
        {
            "url": origin,
            "steps": [
                {
                    "action": "click",
                    "locator": {"selector": "#submit"},
                    "verify": [text_check("#receipt", "wrong-receipt")],
                },
                {"action": "click", "locator": {"selector": "#submit"}},
            ],
            "verify": [text_check("#receipt", "receipt-2:")],
        },
        tmp_path,
        origin,
        browser_executable,
        seconds=3,
    )
    assert len(state["submissions"]) == 1
    assert result["outcome"] == "unknown" and len(result["steps"]) == 1


def test_lost_claim_stops_write_after_earlier_action(website, browser_executable, tmp_path):
    origin, state = website
    claims = []

    def check_claim():
        claims.append(True)
        if len(claims) > 1:
            raise RuntimeError("worker lease lost")

    result = asyncio.run(
        execute_browser_plan(
            {
                "url": origin,
                "steps": [
                    {"action": "fill", "locator": {"label": "Name"}, "value": "Alice"},
                    {"action": "click", "locator": {"selector": "#submit"}},
                ],
                "verify": [text_check("#receipt", "receipt-1:Alice")],
            },
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + 10,
            before_action=check_claim,
        )
    )
    assert len(claims) == 2 and not state["submissions"]
    assert not result["success"] and result["reconciliation_required"]
    assert result["outcome"] == "unknown"


def test_strict_locator_never_chooses_first_match(website, browser_executable, tmp_path):
    origin, _ = website
    result = run(
        {
            "url": origin + "/duplicate",
            "steps": [
                {"action": "click", "locator": {"role": "button", "name": "Submit"}},
            ],
            "verify": [text_check("body", "done")],
        },
        tmp_path,
        origin,
        browser_executable,
    )
    assert not result["success"] and result["outcome"] == "unknown"
    assert result["error_code"] == "browser_execution_failed"


@pytest.mark.parametrize("adapter", ["agent", "computer"])
def test_observation_redacts_prefilled_form_and_contenteditable_values(
    website, browser_executable, tmp_path, adapter
):
    origin, _ = website
    if adapter == "computer":
        observation = _computer_observation(origin, browser_executable)
        assert observation["form_values_redacted"]
        snapshot = observation["aria_snapshot"]
    else:
        result = run(
            {"url": origin + "/prefilled", "observe": True}, tmp_path, origin, browser_executable
        )
        assert result["success"] and result["form_values_redacted"], result
        snapshot = result["snapshot"]
    for value in (
        "token-secret-123",
        "textarea-secret-one",
        "textarea-secret-two",
        "rich-secret-one",
        "rich-secret-two",
        "profile-secret",
        "private-profile-name",
    ):
        assert value not in snapshot
    assert 'textbox "API token"' in snapshot and 'textbox "Notes"' in snapshot
    assert 'button "Continue"' in snapshot and "public page description" in snapshot


def test_observation_returns_no_snapshot_when_control_inspection_exceeds_bound(
    website, browser_executable, tmp_path
):
    origin, _ = website
    result = run(
        {"url": origin + "/privacy-limit", "observe": True}, tmp_path, origin, browser_executable
    )
    assert not result["success"] and "snapshot" not in result
    assert "over-limit-secret" not in json.dumps(result)


def test_explicit_popup_tab_and_original_tab_are_verified(website, browser_executable, tmp_path):
    origin, _ = website
    result = run(
        {
            "url": origin + "/tab-parent",
            "steps": [
                {
                    "action": "click",
                    "locator": {"role": "link", "name": "Open child"},
                    "open_tab": "child",
                    "verify": [
                        {**text_check("#child", "child tab"), "tab": "child"},
                        {**text_check("#session", "tenant=alice"), "tab": "child"},
                    ],
                },
                {
                    "action": "fill",
                    "tab": "child",
                    "locator": {"label": "Child value"},
                    "value": "verified",
                },
            ],
            "verify": [
                {
                    "kind": "value",
                    "tab": "child",
                    "locator": {"label": "Child value"},
                    "expected": "verified",
                },
                {**text_check("#child", "child tab"), "tab": "child"},
                {"kind": "url", "expected": origin + "/tab-parent", "tab": "main"},
            ],
        },
        tmp_path,
        origin,
        browser_executable,
    )
    assert result["success"] and result["verified"], result
    assert result["steps"][0]["opened_tab"] == "child"


def test_unplanned_popup_cannot_be_reported_as_verified(website, browser_executable, tmp_path):
    origin, _ = website
    result = run(
        {
            "url": origin + "/tab-parent",
            "steps": [{"action": "click", "locator": {"role": "link", "name": "Open child"}}],
            "verify": [{"kind": "url", "expected": origin + "/tab-parent"}],
        },
        tmp_path,
        origin,
        browser_executable,
    )
    assert not result["success"] and not result["verified"], result
    assert result["reconciliation_required"] and not result["retryable"]


def test_unknown_tab_is_rejected_before_execution(tmp_path):
    result = run(
        {
            "url": "http://localhost",
            "steps": [{"action": "click", "locator": {"selector": "button"}, "tab": "missing"}],
            "verify": [text_check("p", "done")],
        },
        tmp_path,
        "http://localhost",
        None,
    )
    assert result["error_code"] == "invalid_browser_plan"
    assert not result["reconciliation_required"]


def test_desktop_verifies_inside_explicit_iframe(website, browser_executable):
    from app.desktop_automation.computer_browser import PlaywrightComputer

    origin, _ = website
    result = PlaywrightComputer((origin,), executable_path=browser_executable).execute(
        [{"action": "navigate", "url": origin + "/embedded-private-form"}],
        {
            "kind": "visible",
            "target": {"frame": "#private-frame", "role": "button", "name": "Continue"},
            "expected": True,
        },
        lambda: False,
    )
    assert result["success"] and result["verified"], result


@pytest.mark.parametrize("adapter", ["agent", "computer"])
def test_explicit_same_origin_redirects_preserve_final_document_and_cookie(
    website, browser_executable, tmp_path, adapter
):
    origin, state = website
    url = origin + "/login/start"
    if adapter == "computer":
        from app.desktop_automation.computer_browser import PlaywrightComputer

        result = PlaywrightComputer((origin,), executable_path=browser_executable).execute(
            [{"action": "navigate", "url": url}],
            {"kind": "text", "target": {"selector": "#state"}, "expected": "tenant=alice"},
            lambda: False,
        )
        assert result["success"] and result["verified"], result.get("error_code")
        assert result["observation"]["url"] == origin + "/cookies/read"
    else:
        result = run(
            {"url": url, "verify": [text_check("#state", "tenant=alice")]},
            tmp_path,
            origin,
            browser_executable,
        )
        assert result["success"] and result["verified"], result
        assert result["url"] == origin + "/cookies/read"
    for path in ("/login/start", "/login/continue", "/cookies/read"):
        assert state["requests"].count(path) == 1


@pytest.mark.parametrize("adapter", ["agent", "computer"])
@pytest.mark.parametrize("path,request_count", [("/redirect-loop", 1), ("/redirect-limit/0", 9)])
def test_explicit_redirect_loop_is_bounded(
    website, browser_executable, tmp_path, adapter, path, request_count
):
    origin, state = website
    url = origin + path
    if adapter == "computer":
        from app.desktop_automation.computer_browser import PlaywrightComputer

        result = PlaywrightComputer((origin,), executable_path=browser_executable).execute(
            [{"action": "navigate", "url": url}],
            {"kind": "url", "expected": url},
            lambda: False,
        )
        assert result["error_code"] == "computer_redirect_blocked"
    else:
        result = run({"url": url, "observe": True}, tmp_path, origin, browser_executable)
        assert result["error_code"] == "browser_policy_denied"
    assert not result["success"]
    assert (
        len([request for request in state["requests"] if request.startswith("/redirect")])
        == request_count
    )


@pytest.mark.parametrize("adapter", ["agent", "computer"])
def test_post_navigation_redirect_is_never_replayed(website, browser_executable, tmp_path, adapter):
    origin, state = website
    url = origin + "/post-navigation"
    if adapter == "computer":
        from app.desktop_automation.computer_browser import PlaywrightComputer

        result = PlaywrightComputer((origin,), executable_path=browser_executable).execute(
            [
                {"action": "navigate", "url": url},
                {"action": "click", "target": {"role": "button", "name": "Save"}},
            ],
            {"kind": "url", "expected": origin + "/duplicate-write"},
            lambda: False,
        )
    else:
        result = run(
            {
                "url": url,
                "steps": [{"action": "click", "locator": {"role": "button", "name": "Save"}}],
                "verify": [{"kind": "url", "expected": origin + "/duplicate-write"}],
            },
            tmp_path,
            origin,
            browser_executable,
        )
    assert not result["success"] and result["reconciliation_required"] and not result["retryable"]
    assert state["submissions"] == ["saved"]
    assert "/duplicate-write" not in state["requests"]


def test_desktop_loses_browser_after_confirmed_write_no_followup(
    website, browser_executable, monkeypatch
):
    from playwright.sync_api import Locator

    from app.desktop_automation.computer_browser import PlaywrightComputer

    origin, state = website
    click = Locator.click

    def close_browser_after_receipt(locator, **kwargs):
        click(locator, **kwargs)
        # Wait for a real server receipt before removing the browser under test.
        locator.page.locator("#receipt").wait_for(state="visible", timeout=5000)
        assert state["submissions"]
        locator.page.context.browser.close()

    monkeypatch.setattr(Locator, "click", close_browser_after_receipt)
    result = PlaywrightComputer((origin,), executable_path=browser_executable).execute(
        [
            {"action": "navigate", "url": origin},
            {"action": "click", "target": {"selector": "#submit"}},
            {"action": "click", "target": {"selector": "#submit"}},
        ],
        {"kind": "text", "target": {"selector": "#receipt"}, "expected": "receipt-2:"},
        lambda: False,
    )
    assert len(state["submissions"]) == 1
    assert result["error_code"] == "computer_browser_interrupted", result
    assert not result["success"] and not result["verified"] and not result["retryable"]
    assert result["outcome"] == "unknown" and result["reconciliation_required"]


@pytest.mark.parametrize("adapter", ["agent", "computer"])
@pytest.mark.parametrize("path", ["/status-200", "/status-404", "/status-500", "/status-redirect"])
def test_top_level_document_http_status(website, browser_executable, tmp_path, path, adapter):
    origin, state = website
    url = origin + path
    final = origin + "/status-404" if path == "/status-redirect" else url
    good = path == "/status-200"
    if adapter == "computer":
        from app.desktop_automation.computer_browser import PlaywrightComputer

        plan = [{"action": "navigate", "url": url}]
        if not good:
            plan.append({"action": "click", "target": {"role": "button", "name": "Save"}})
        result = PlaywrightComputer((origin,), executable_path=browser_executable).execute(
            plan, {"kind": "url", "expected": final}, lambda: False
        )
        if not good:
            assert result["steps_completed"] == 0
            assert result["error_code"] == "computer_navigation_http_error"
    else:
        steps = [] if good else [{"action": "click", "locator": {"role": "button", "name": "Save"}}]
        result = run(
            {"url": url, "steps": steps, "verify": [{"kind": "url", "expected": final}]},
            tmp_path,
            origin,
            browser_executable,
        )
        if not good:
            assert result["steps"] == [] and result["error_code"] == "browser_execution_failed"
    assert result["success"] is good and result["verified"] is good
    assert final.removeprefix(origin) in state["requests"] and not state["submissions"]


@pytest.mark.parametrize(
    ("fixture_path", "decision", "expected", "revoke", "allowed"),
    [
        ("/confirm", "accept", "Record 42?", False, True),
        ("/confirm", "dismiss", "Record 42?", False, True),
        ("/confirm", "accept", "Other message", False, False),
        ("/confirm", "omit", "", False, False),
        ("/confirm", "accept", "Record 42?", True, False),
        ("/confirm-twice", "accept", "Record 42?", False, False),
        ("/alert", "accept", "Record 42?", False, False),
        ("/no-confirm", "accept", "Record 42?", False, False),
    ],
)
def test_scoped_native_confirm_requires_fresh_authority_and_exact_message(
    website, browser_executable, tmp_path, fixture_path, decision, expected, revoke, allowed
):
    from app.domain.browser_contract import BrowserExecute

    origin, state = website
    step = {"action": "click", "locator": {"selector": "#submit"}}
    if decision != "omit":
        step["confirm"] = {
            "origin": origin,
            "decision": decision,
            "message_sha256": hashlib.sha256(expected.encode()).hexdigest(),
        }
    plan = BrowserExecute.model_validate(
        {
            "url": origin + fixture_path,
            "steps": [step],
            "verify": [text_check("#state", "saved" if decision == "accept" else "dismissed")],
        }
    ).model_dump(exclude_none=True)
    calls = 0

    def recheck():
        nonlocal calls
        calls += 1
        if revoke and calls == 2:
            raise PermissionError("fixture lease revoked")

    result = asyncio.run(
        execute_browser_plan(
            plan,
            artifact_dir=tmp_path,
            allowed_origins=frozenset({origin}),
            executable_path=browser_executable,
            deadline_monotonic=time.monotonic() + 6,
            before_action=recheck,
        )
    )
    assert result["success"] is allowed, result
    assert len(state["submissions"]) == (1 if allowed and decision == "accept" else 0)
    if allowed:
        assert result["verified"] and result["steps"][0]["dialog"] == {
            "type": "confirm",
            "matched": True,
            "decision": decision,
        }
        assert calls >= 2
    else:
        assert result["error_code"] == "browser_dialog_blocked", result
        assert not result["retryable"] and not result["verified"]
    assert "Record 42?" not in json.dumps(result)


@pytest.mark.parametrize("change", ["origin", "decision", "message"])
def test_changing_native_confirm_invalidates_original_approval_hash(change):
    from app.application.agent_orchestrator.approval_grant import _params_hash
    from app.application.agent_orchestrator.run_models import AgentStep
    from app.domain.browser_contract import BrowserExecute

    spec = {"origin": "https://a.test", "decision": "accept", "message_sha256": "a" * 64}
    step = {"action": "click", "locator": {"selector": "#button"}, "confirm": spec}
    plan = {"url": "https://a.test", "steps": [step], "verify": [text_check("#state", "ok")]}
    def params_hash():
        params = BrowserExecute.model_validate(plan).model_dump(exclude_none=True)
        return _params_hash(AgentStep(node_id="review", tool_id="browser", action="execute", params=params))

    expected = params_hash()
    field, value = {"origin": ("origin", "https://b.test"), "decision": ("decision", "dismiss"),
                    "message": ("message_sha256", "b" * 64)}[change]
    spec[field] = value
    assert params_hash() != expected
