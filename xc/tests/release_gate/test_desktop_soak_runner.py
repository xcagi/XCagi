"""Exercise collector failure boundaries with local HTTP and real owned processes.

These are regression tests, never Windows/macOS acceptance measurements.
"""

from __future__ import annotations

import argparse
import asyncio
import errno
import hashlib
import importlib.util
import json
import signal
import subprocess
import sys
import threading
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import httpx
import psutil
import pytest

SHA = "a" * 40
VERSION = "1.0.0.7"


@pytest.fixture
def runner(monkeypatch):
    directory = Path(__file__).resolve().parents[2] / "scripts/release"
    monkeypatch.syspath_prepend(str(directory))
    spec = importlib.util.spec_from_file_location(
        "desktop_soak_under_test", directory / "desktop_soak.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    "system,architecture", [("Windows", "x64"), ("Darwin", "arm64"), ("Darwin", "x64")]
)
@pytest.mark.parametrize("fault", [None, "desktop", "backend", "invalid_header"])
def test_installed_machine_fields_bind_both_executables(
    runner, tmp_path, monkeypatch, system, architecture, fault
):
    def executable(arch):
        if system == "Darwin":
            return bytes.fromhex("cffaedfe") + (
                0x100000C if arch == "arm64" else 0x1000007
            ).to_bytes(4, "little")
        return (
            b"MZ"
            + bytes(58)
            + (64).to_bytes(4, "little")
            + b"PE\x00\x00"
            + (0xAA64 if arch == "arm64" else 0x8664).to_bytes(2, "little")
        )

    monkeypatch.setattr(runner.platform, "system", lambda: system)
    monkeypatch.setattr(
        runner.platform, "machine", lambda: "AMD64" if architecture == "x64" else "arm64"
    )
    binary = tmp_path / ("XCAGI.app/Contents/MacOS/XCAGI" if system == "Darwin" else "XCAGI.exe")
    resources = (
        binary.parent.parent / "Resources" if system == "Darwin" else binary.parent / "resources"
    )
    backend = (
        resources / "backend" / ("xcagi-backend" if system == "Darwin" else "xcagi-backend.exe")
    )
    for target in (binary, backend):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(executable(architecture))
    (resources / "build-info.json").write_text(json.dumps({"gitSha": SHA, "version": VERSION}))
    (resources / "app.asar").write_bytes(b"fixture application bytes")
    if fault:
        wrong = "arm64" if architecture == "x64" else "x64"
        target = backend if fault == "backend" else binary
        target.write_bytes(b"not an executable" if fault == "invalid_header" else executable(wrong))
        with pytest.raises(ValueError, match="native_.*(invalid|mismatch)"):
            runner.artifact_identity(binary, SHA, VERSION)
    else:
        identity, observed = runner.artifact_identity(binary, SHA, VERSION)
        assert observed == backend and identity["architecture"] == architecture
        assert identity["executable_sha256"] == hashlib.sha256(binary.read_bytes()).hexdigest()
        assert identity["backend_sha256"] == hashlib.sha256(backend.read_bytes()).hexdigest()


@pytest.mark.parametrize("value,error", [(0, 0), (1, 0), (0, errno.ENOENT), (0, errno.EIO), (2, 0)])
def test_rosetta_query_distinguishes_native_translated_and_failed_observations(
    runner, monkeypatch, value, error
):
    def query(name, observed, size, *_):
        assert name == b"sysctl.proc_translated"
        observed._obj.value = value
        return -1 if error else 0

    monkeypatch.setattr(
        runner.ctypes, "CDLL", lambda *_args, **_kwargs: SimpleNamespace(sysctlbyname=query)
    )
    monkeypatch.setattr(runner.ctypes, "get_errno", lambda: error)
    if error == errno.EIO or value == 2:
        with pytest.raises(ValueError, match="native_translation_status_"):
            runner.rosetta_translated()
    else:
        assert runner.rosetta_translated() is (value == 1)


@pytest.mark.parametrize(
    "lost", ["child", "child_lookup", "backend", "root", "replaced_backend", "churn", "denied"]
)
def test_snapshot_retries_only_noncritical_process_disappearance(runner, lost):
    binary = str(Path(sys.executable).resolve())

    def process(pid, *, created=1.0, parent=1):
        return SimpleNamespace(
            pid=pid,
            create_time=lambda: created,
            ppid=lambda: parent,
            exe=lambda: binary,
            is_running=lambda: True,
            oneshot=nullcontext,
            cpu_times=lambda: SimpleNamespace(user=0, system=0),
            memory_info=lambda: SimpleNamespace(rss=1024),
            num_fds=lambda: 1,
            num_handles=lambda: 1,
        )

    def disappear(pid, error=psutil.NoSuchProcess):
        def get_info():
            raise error(pid)

        return get_info

    root, backend, child = process(100), process(200, parent=100), process(300, parent=100)
    child.exe = lambda: str(Path(__file__).resolve())  # Not an owned backend.
    lost_process = {"root": root, "backend": backend}.get(lost, child)
    if lost == "child_lookup":
        child.ppid = disappear(child.pid)
    else:
        error = psutil.AccessDenied if lost == "denied" else psutil.NoSuchProcess
        lost_process.memory_info = disappear(lost_process.pid, error)
    owner = process(200, created=2.0, parent=100) if lost == "replaced_backend" else backend
    snapshots = iter(
        ([root, backend, child], [root, owner, child] if lost == "churn" else [root, owner])
    )
    tree = runner.ProcessTree.__new__(runner.ProcessTree)
    tree.root, tree.binary, tree.backend = root, Path(binary), Path(binary)
    tree.previous_at, tree.previous_cpu = 0, {(100, 1.0): 0}
    tree.living = lambda: next(snapshots)
    if lost in {"child", "child_lookup"}:
        sample = tree.sample()
        assert sample["process_count"] == 2 and sample["rss_bytes"] == 2048
        assert sample["backend_pid"] == 200 and sample["backend_create_time"] == 1.0
    else:
        error = {
            "backend": psutil.NoSuchProcess,
            "root": psutil.NoSuchProcess,
            "denied": psutil.AccessDenied,
        }.get(lost, ValueError)
        with pytest.raises(error):
            tree.sample()
        assert tree.previous_at == 0 and tree.previous_cpu == {(100, 1.0): 0}


@pytest.fixture
def endpoint_server():
    runtime = {"status": "healthy", "blockers": [], "degraded_reasons": []}
    responses = {
        "/api/ping": (200, {"pong": True}),
        "/api/health": (
            200,
            {"status": "healthy", "git_sha": SHA, "runtime": runtime, "degradedReasons": []},
        ),
        "/api/desktop/status": (
            200,
            {
                "desktopMode": True,
                "readyForUi": True,
                "runtimeStatus": "healthy",
                "degraded": False,
                "degradedReasons": [],
                "runtimeIntegrity": runtime,
            },
        ),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, payload = responses[self.path]
            self.send_response(status)
            self.end_headers()
            self.wfile.write(
                payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            )

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}", timeout=1, trust_env=False
        ) as client:
            yield responses, client
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_probe_observes_all_healthy_endpoints(runner, endpoint_server):
    _, client = endpoint_server
    assert runner.probe(client, SHA) == dict.fromkeys(
        ("/api/ping", "/api/health", "/api/desktop/status"), True
    )


@pytest.mark.parametrize(
    "endpoint,status,changes",
    [
        ("/api/health", 503, {}),
        ("/api/health", 200, {"git_sha": "b" * 40}),
        ("/api/health", 200, {"runtime": None}),
        ("/api/health", 200, {"runtime": []}),
        ("/api/health", 200, {"runtime": {"status": "healthy", "blockers": ["runtime_blocked"]}}),
        ("/api/desktop/status", 200, {"readyForUi": False}),
        ("/api/desktop/status", 200, {"degraded": True}),
        ("/api/desktop/status", 200, {"runtimeIntegrity": None}),
        ("/api/desktop/status", 200, {"runtimeIntegrity": {}}),
        (
            "/api/desktop/status",
            200,
            {"runtimeIntegrity": {"status": "healthy", "blockers": ["runtime_blocked"]}},
        ),
    ],
)
def test_one_failed_endpoint_cannot_be_reset_by_the_next_success(
    runner, endpoint_server, endpoint, status, changes
):
    responses, client = endpoint_server
    responses[endpoint] = status, {**responses[endpoint][1], **changes}
    for _ in range(2):
        result = runner.probe(client, SHA)
        assert result[endpoint] is False
        assert all(value for path, value in result.items() if path != endpoint)


def test_http_success_with_malformed_json_is_not_readiness(runner, endpoint_server):
    responses, client = endpoint_server
    responses["/api/ping"] = 200, b"not-json"
    assert runner.probe(client, SHA)["/api/ping"] is False


@pytest.fixture
def spawn_owned():
    children = []

    def spawn(code):
        child = subprocess.Popen(
            [sys.executable, "-u", "-c", "print('owned-fixture-ready', flush=True)\n" + code],
            stdout=subprocess.PIPE,
            text=True,
        )
        children.append(child)
        assert child.stdout.readline() == "owned-fixture-ready\n"
        return child

    yield spawn
    for child in children:
        if child.poll() is None:
            try:
                descendants = psutil.Process(child.pid).children(recursive=True)
            except psutil.NoSuchProcess:
                descendants = []
            # Windows terminate() does not invoke the parent's Python SIGTERM
            # handler; explicitly reclaim this fixture's descendants on failures.
            for descendant in reversed(descendants):
                try:
                    descendant.kill()
                except psutil.NoSuchProcess:
                    pass
            child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
        if child.stdout:
            child.stdout.close()


PARENT = """
import signal, subprocess, sys, time
child = subprocess.Popen(
    [sys.executable, '-c', 'import time; print("ready", flush=True); time.sleep(120)'],
    stdout=subprocess.PIPE, text=True,
)
assert child.stdout.readline() == 'ready\\n'
child.stdout.close()
def stop(*_args):
    child.terminate()
    child.wait(timeout=5)
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
print(child.pid, flush=True)
time.sleep(120)
stop()
"""


def test_real_process_tree_metrics_and_cleanup_preserve_unrelated_process(runner, spawn_owned):
    parent = spawn_owned(PARENT)
    backend_pid = int(parent.stdout.readline())
    unrelated = spawn_owned("import time; time.sleep(120)")
    # Framework Python on macOS re-execs a different image from sys.executable.
    # Both ready handshakes precede observing these owned processes' actual images.
    executable = Path(psutil.Process(parent.pid).exe())
    backend = Path(psutil.Process(backend_pid).exe())
    tree = runner.ProcessTree(parent.pid, executable, backend)
    sample = tree.sample()
    assert sample["root_pid"] == parent.pid and sample["backend_pid"] == backend_pid
    assert sample["process_count"] >= 2 and sample["rss_bytes"] > 0
    assert sample["handles"] > 0 and sample["root_create_time"] > 0
    assert tree.cleanup() == 0
    assert parent.poll() is not None
    assert unrelated.poll() is None
    assert tree.cleanup() == 0


def test_wrong_executable_or_missing_owned_backend_cannot_be_measured(
    runner, spawn_owned, tmp_path
):
    parent = spawn_owned("import time; time.sleep(120)")
    executable = Path(psutil.Process(parent.pid).exe())
    tree = runner.ProcessTree(parent.pid, executable, executable)
    with pytest.raises(ValueError, match="owned_backend_missing_or_ambiguous"):
        tree.sample()
    impostor = tmp_path / "different-executable"
    impostor.write_bytes(b"not the launched process")
    tree.binary = impostor
    with pytest.raises(ValueError, match="desktop_process_missing_or_replaced"):
        tree.sample()
    assert tree.cleanup() == 0


def test_child_disappearing_during_observation_does_not_abort_cleanup(
    runner, spawn_owned, monkeypatch
):
    parent = spawn_owned(PARENT)
    backend_pid = int(parent.stdout.readline())
    executable = Path(psutil.Process(parent.pid).exe())
    backend = Path(psutil.Process(backend_pid).exe())
    tree = runner.ProcessTree(parent.pid, executable, backend)
    observed = next(p for p in tree.living() if p.pid == backend_pid)
    monkeypatch.setattr(tree.root, "children", lambda recursive: [])

    def disappear():
        observed.kill()
        raise psutil.NoSuchProcess(backend_pid)

    monkeypatch.setattr(observed, "status", disappear)
    assert [p.pid for p in tree.living()] == [parent.pid]
    assert tree.cleanup() == 0


def arguments(tmp_path):
    return argparse.Namespace(
        binary=Path(sys.executable).resolve(),
        release_sha=SHA,
        product_version=VERSION,
        output=tmp_path / "native.json",
        duration_seconds=28800,
        interval_seconds=30,
    )


@pytest.fixture
def event_observer(runner, tmp_path):
    args = arguments(tmp_path)
    report = {"phase": "steady", "events": [], "blockers": [], "samples": []}
    desktop = runner.Desktop(args, None, tmp_path / "profile", args.binary, report)

    class Page:
        def __init__(self):
            self.listeners = {}

        def on(self, name, callback):
            self.listeners.setdefault(name, []).append(callback)

        def emit(self, name, *values):
            for callback in tuple(self.listeners.get(name, [])):
                callback(*values)

    page = Page()
    desktop.observe_page(page)
    try:
        yield desktop, report, page
    finally:
        desktop.client.close()


def test_crash_between_samples_is_immediately_persisted_and_blocks_acceptance(event_observer):
    desktop, report, page = event_observer
    report["samples"].append({"elapsed_seconds": 0, "gui": True})
    desktop.observe_page(page)  # Reattaching the same observer must not duplicate events.
    page.emit("crash", page)
    persisted = json.loads(desktop.args.output.read_text())
    assert persisted["samples"] == [{"elapsed_seconds": 0, "gui": True}]
    assert persisted["blockers"] == ["unexpected_renderer_event"]
    assert len(persisted["events"]) == 1
    assert persisted["events"][0]["kind"] == "renderer_crash"
    assert persisted["events"][0]["phase"] == "steady"


def test_page_error_is_redacted_and_is_not_allowed_during_injected_crash(event_observer):
    desktop, report, page = event_observer
    report["phase"] = "renderer_crash"
    message = "login failed: user=private-account password=private-credential"
    page.emit("pageerror", RuntimeError(message))
    evidence = desktop.args.output.read_text()
    persisted = json.loads(evidence)
    assert persisted["blockers"] == ["unexpected_renderer_event"]
    assert persisted["events"][0]["kind"] == "renderer_page_error"
    assert persisted["events"][0]["message_sha256"] == hashlib.sha256(message.encode()).hexdigest()
    assert "private-account" not in evidence and "private-credential" not in evidence


def test_renderer_event_overflow_stays_bounded_and_blocks_acceptance(event_observer):
    desktop, report, page = event_observer
    report["phase"] = "renderer_crash"
    for _ in range(100):
        page.emit("crash", page)
    assert report["blockers"] == []
    for _ in range(20):
        page.emit("crash", page)
    persisted = json.loads(desktop.args.output.read_text())
    assert len(report["events"]) == len(persisted["events"]) == 100
    assert report["blockers"] == persisted["blockers"] == ["renderer_event_limit_exceeded"]


def test_linux_writes_blocked_receipt_without_launching_or_leaking_credentials(
    runner, tmp_path, monkeypatch
):
    monkeypatch.setattr(runner.platform, "system", lambda: "Linux")
    monkeypatch.setenv("XCAGI_TEST_USER", "must-not-publish-user")
    monkeypatch.setenv("XCAGI_TEST_PASS", "must-not-publish-password")
    args = arguments(tmp_path)
    assert asyncio.run(runner.run(args)) == 1
    evidence = args.output.read_text()
    report = json.loads(evidence)
    assert report["status"] == "blocked" and report["platform"] == "unsupported"
    assert report["blockers"] == ["native_windows_or_macos_required"]
    assert report["samples"] == [] and report["finished_at"]
    assert "must-not-publish" not in evidence and not args.output.with_suffix(".tmp").exists()


@pytest.mark.parametrize("fault", ["target", "translated", "unknown"])
def test_macos_target_or_translation_mismatch_blocks_before_launch(
    runner, tmp_path, monkeypatch, fault
):
    monkeypatch.setattr(runner.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(runner.platform, "machine", lambda: "x86_64")
    args = arguments(tmp_path)
    args.platform = "macos-arm64" if fault == "target" else "macos-x64"

    def observe():
        if fault == "unknown":
            raise ValueError("native_translation_status_unavailable")
        return True

    monkeypatch.setattr(runner, "rosetta_translated", observe)
    assert asyncio.run(runner.run(args)) == 1
    report = json.loads(args.output.read_text())
    assert report["status"] == "blocked" and report["samples"] == []
    assert report["blockers"] == [
        {
            "target": "requested_native_target_mismatch",
            "translated": "native_macos_execution_required",
            "unknown": "native_translation_status_unavailable",
        }[fault]
    ]
    if fault == "translated":
        assert report["machine"]["rosetta_translated"] is True


def test_cancellation_cleans_owned_process_and_commits_failure_receipt(
    runner, tmp_path, monkeypatch, spawn_owned
):
    monkeypatch.setattr(runner.platform, "system", lambda: "Windows")
    monkeypatch.setattr(runner.platform, "machine", lambda: "AMD64")
    monkeypatch.setenv("XCAGI_TEST_USER", "acceptance-fixture")
    monkeypatch.setenv("XCAGI_TEST_PASS", "private-fixture-password")
    args = arguments(tmp_path)
    monkeypatch.setattr(runner, "artifact_identity", lambda *_: ({}, args.binary))
    spawned = []

    class UnusedDriver:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *_args):
            return False

    # The failure occurs before GUI attachment; keep optional browser dependencies
    # outside core backend tests while exercising real cancellation and processes.
    monkeypatch.setitem(
        sys.modules,
        "playwright.async_api",
        SimpleNamespace(Error=RuntimeError, async_playwright=UnusedDriver),
    )

    async def exercise():
        started = asyncio.Event()

        async def interrupted_launch(desktop):
            desktop.child = spawn_owned("import time; time.sleep(120)")
            spawned.append(desktop.child)
            executable = Path(psutil.Process(desktop.child.pid).exe())
            desktop.tree = runner.ProcessTree(desktop.child.pid, executable, executable)
            started.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(runner.Desktop, "launch", interrupted_launch)
        task = asyncio.create_task(runner.run(args))
        await asyncio.wait_for(started.wait(), timeout=15)
        task.cancel()
        return await asyncio.wait_for(task, timeout=30)

    assert asyncio.run(exercise()) == 1
    report = json.loads(args.output.read_text())
    assert report["status"] == "blocked" and "CancelledError" in report["blockers"]
    assert report["samples"] == [] and spawned[0].poll() is not None
    assert "private-fixture-password" not in args.output.read_text()


def test_checkpoint_rejects_nonfinite_values_without_destroying_previous_evidence(runner, tmp_path):
    path = tmp_path / "checkpoint.json"
    runner.checkpoint(path, {"status": "running", "samples": [1]})
    before = path.read_bytes()
    with pytest.raises(ValueError):
        runner.checkpoint(path, {"samples": [float("nan")]})
    assert path.read_bytes() == before

@pytest.mark.parametrize("root_state", ["running", "gone", "reused", "zombie"])
def test_owned_descendants_remain_discoverable(runner, root_state):
    class Process:
        def __init__(self, pid, state="running"):
            self.pid, self.state, self.descendants = pid, state, []
            self.scans = 0

        def create_time(self):
            return 1.0

        def is_running(self):
            return self.state not in {"gone", "reused"}

        def status(self):
            return psutil.STATUS_ZOMBIE if self.state == "zombie" else psutil.STATUS_RUNNING

        def children(self, recursive):
            assert recursive
            self.scans += 1
            if self.state == "gone":
                raise psutil.NoSuchProcess(self.pid)
            return self.descendants

    root = Process(100, root_state)
    known = Process(200)
    new_child = Process(300)
    unrelated = Process(400)
    known.descendants = [new_child]
    root.descendants = [known, new_child] if root_state == "running" else [unrelated]
    tree = runner.ProcessTree.__new__(runner.ProcessTree)
    tree.root = root
    tree.known = {(100, 1.0): root, (200, 1.0): known}
    expected = {100, 200, 300} if root_state == "running" else {200, 300}
    assert {p.pid for p in tree.living()} == expected
    assert unrelated.scans == 0
    assert known.scans == (0 if root_state == "running" else 1)


@pytest.mark.parametrize("late", ["none", "child", "denied"])
def test_cleanup_rechecks_owned_processes(runner, monkeypatch, late):
    tree = runner.ProcessTree.__new__(runner.ProcessTree)
    tree.known = {}
    late_child = object()
    calls = 0

    def living():
        nonlocal calls
        calls += 1
        if calls == 1 or late == "none":
            return []
        if late == "denied":
            raise psutil.AccessDenied(123)
        return [late_child]

    tree.living = living
    monkeypatch.setattr(runner.psutil, "wait_procs", lambda processes, timeout: ([], []))
    assert tree.cleanup() == (0 if late == "none" else 1)


@pytest.mark.parametrize(
    "case", ["clean", "late_drains", "late_remains", "denied", "root_timeout", "bad_lifecycle"]
)
def test_quit_observes_descendants_until_graceful_exit(runner, monkeypatch, tmp_path, case):
    from unittest.mock import AsyncMock

    clock = 0.0
    observations = []

    async def advance(seconds):
        nonlocal clock
        clock += seconds

    def living():
        observations.append(clock)
        if clock >= 0.2 and case == "denied":
            raise psutil.AccessDenied(300)
        if case == "late_remains" and clock >= 0.1:
            return [object()]
        if case == "late_drains" and 0.1 <= clock < 0.5:
            return [object()]
        return []

    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: clock))
    monkeypatch.setattr(
        runner, "asyncio", SimpleNamespace(sleep=advance, to_thread=asyncio.to_thread)
    )
    monkeypatch.setattr(runner.psutil, "wait_procs", lambda *_args, **_kwargs: ([], []))
    monkeypatch.setitem(sys.modules, "playwright.async_api", SimpleNamespace(Error=RuntimeError))

    def wait(**_kwargs):
        if case == "root_timeout":
            raise subprocess.TimeoutExpired(["desktop"], 30)
        return 0

    desktop = runner.Desktop.__new__(runner.Desktop)
    desktop.tree = SimpleNamespace(living=living, known={})
    desktop.child = SimpleNamespace(
        pid=100,
        args=["desktop"],
        poll=lambda: None if case == "root_timeout" or clock < 0.2 else 0,
        wait=wait,
    )
    desktop.page = SimpleNamespace(keyboard=SimpleNamespace(press=AsyncMock()))
    browser = desktop.browser = SimpleNamespace(close=AsyncMock())
    desktop.profile = tmp_path
    (tmp_path / "session-lifecycle.json").write_text(
        json.dumps({"clean": case != "bad_lifecycle", "pid": 100})
    )
    if case == "root_timeout":
        with pytest.raises(subprocess.TimeoutExpired):
            asyncio.run(desktop.quit())
    elif case == "denied":
        with pytest.raises(psutil.AccessDenied):
            asyncio.run(desktop.quit())
    elif case in {"late_remains", "bad_lifecycle"}:
        with pytest.raises(ValueError, match="unclean_exit_or_orphan_processes"):
            asyncio.run(desktop.quit())
    else:
        assert asyncio.run(desktop.quit()) == 0
        browser.close.assert_awaited_once()
        if case == "late_drains":
            assert any(0.1 <= point < 0.5 for point in observations)
            assert observations[-1] >= 0.5
    if case in {"root_timeout", "denied", "late_remains", "bad_lifecycle"}:
        browser.close.assert_not_awaited()
