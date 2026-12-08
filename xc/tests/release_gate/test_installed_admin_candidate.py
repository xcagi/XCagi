"""Check the real Vite build after installing an archive into an isolated host root."""

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest


@pytest.mark.skipif(
    not os.environ.get("XCAGI_TEST_BUILT_ADMIN_SHA"),
    reason="The web-build job provides a freshly compiled admin candidate",
)
def test_installed_admin_build_serves_reviewed_bytes(tmp_path, monkeypatch):
    import uvicorn
    from fastapi import FastAPI

    from app.fastapi_app import static_mounts

    root = Path(__file__).resolve().parents[2]
    verifier = root / "scripts/deploy/lib/verify_admin_console.py"
    git_sha = os.environ["XCAGI_TEST_BUILT_ADMIN_SHA"]
    dist = root / "templates/admin-vue-dist"
    # Stamp only private copies of this build. Installation must include hidden metadata.
    candidate = tmp_path / "candidate"
    shutil.copytree(dist, candidate)
    command = [sys.executable, str(verifier)]
    stamped = subprocess.check_output(
        [*command, "--root", str(candidate), "--stamp-git-sha", git_sha], text=True
    )
    identity = json.loads(stamped)
    archive = shutil.make_archive(str(tmp_path / "admin"), "gztar", root_dir=candidate)
    installed = tmp_path / "installed" / "templates" / "admin-vue-dist"
    shutil.unpack_archive(archive, installed, filter="data")
    monkeypatch.setattr(static_mounts, "get_base_dir", lambda: str(installed.parents[1]))
    app = FastAPI()
    static_mounts.mount_admin_console_static(app)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while thread.is_alive() and not server.started and time.monotonic() < deadline:
                time.sleep(0.02)
            assert server.started
            served = subprocess.check_output(
                [
                    *command,
                    "--root",
                    str(installed),
                    "--expected-git-sha",
                    git_sha,
                    "--expected-sha256",
                    identity["sha256"],
                    "--base-url",
                    f"http://127.0.0.1:{port}/admin/",
                ],
                text=True,
                timeout=130,
            )
            assert json.loads(served) == identity
        finally:
            server.should_exit = True
            thread.join(10)
        assert not thread.is_alive()
