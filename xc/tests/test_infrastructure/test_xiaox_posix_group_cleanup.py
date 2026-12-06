"""Real process controls for the existing Xiaox launch and ownership boundary."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from app.infrastructure.xiaox.launcher import launch_arguments, stop_owned_posix_group

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX session contract")


def _alive(process):
    try:
        return process.is_running() and process.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _kill_fixture(process):
    if _alive(process):
        try:
            process.kill()
        except psutil.NoSuchProcess:
            pass


@pytest.mark.parametrize("inherit_pipes", [True, False])
@pytest.mark.parametrize("close_path", ["group", "sdk"])
def test_launcher_reclaims_owned_descendant_and_preserves_unrelated_process(
    tmp_path: Path, inherit_pipes: bool, close_path: str
):
    marker = tmp_path / "descendant.json"
    binary = tmp_path / "runtime"
    child = (
        "import json, os, sys, time; "
        "from pathlib import Path; "
        "Path(sys.argv[1]).write_text(json.dumps([os.getpid(), os.getsid(0), os.getpgrp()])); "
        "time.sleep(30)"
    )
    binary.write_text(
        f"#!{sys.executable}\n"
        "import subprocess, sys, time\n"
        f"subprocess.Popen([sys.executable, '-c', {child!r}, {str(marker)!r}], "
        + (
            "stdin=subprocess.DEVNULL)\n"
            if inherit_pipes
            else "stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
        )
        + "time.sleep(30)\n",
        encoding="utf-8",
    )
    binary.chmod(0o700)
    plan = tmp_path / "launch.json"
    plan.write_text(
        json.dumps(
            {
                "binary": str(binary),
                "state_dir": str(tmp_path),
                "workspace": str(tmp_path),
                "provider_token": "synthetic",
                "mcp_token": "synthetic",
            }
        ),
        encoding="utf-8",
    )
    plan.chmod(0o600)

    runtime = subprocess.Popen(
        launch_arguments(plan),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    owned = None
    try:
        deadline = time.monotonic() + 5
        while True:
            if marker.exists():
                try:
                    pid, session, group = json.loads(marker.read_text())
                    break
                except json.JSONDecodeError:
                    pass
            assert runtime.poll() is None, "launcher exited before descendant was observed"
            assert time.monotonic() < deadline, "descendant did not become ready"
            time.sleep(0.01)
        owned = psutil.Process(pid)
        assert session == group == runtime.pid
        assert _alive(owned), "positive control: the descendant must actually be running"
        assert unrelated.poll() is None
        assert not stop_owned_posix_group(unrelated), "never signal an unowned host group"
        assert unrelated.poll() is None
        if close_path == "sdk":
            from app.infrastructure.xiaox.transport import _close_sdk_client

            released = []
            client = SimpleNamespace(
                _proc=runtime,
                _router=SimpleNamespace(fail_all=released.append),
                _reader_thread=None,
                _stderr_thread=None,
                _lock=threading.Lock(),
                close=lambda: None,
            )
            _close_sdk_client(client)
            assert client._proc is None and len(released) == 1
            assert all(stream.closed for stream in (runtime.stdin, runtime.stdout, runtime.stderr))
        else:
            assert stop_owned_posix_group(runtime)
            runtime.communicate(timeout=5)  # Inherited output pipes must also reach EOF.
        assert runtime.returncode is not None
        deadline = time.monotonic() + 3
        while _alive(owned) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not _alive(owned), "runtime group cleanup left a live descendant"
        assert unrelated.poll() is None, "cleanup killed an unrelated process"
        assert not stop_owned_posix_group(runtime), "do not signal a reaped group ID"
    finally:
        # Fixture cleanup is not the proof: all assertions occur before this.
        if owned is not None:
            _kill_fixture(owned)
        for process in (runtime, unrelated):
            if process.poll() is None:
                process.kill()
            if process.stdin is not None and process.stdin.closed:
                process.wait(timeout=5)
            else:
                process.communicate(timeout=5)
