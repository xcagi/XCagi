"""Exercise the release health gate over actual loopback HTTP, without deployment."""
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[2] / "scripts/deploy/lib/verify_release_identity.sh"
BUILD = {"git_sha": "a" * 40, "image_digest": "sha256:" + "b" * 64,
         "artifact_sha256": "c" * 64, "admin_console_sha256": "d" * 64}


def call(function, payload, image):
    return subprocess.run(
        ["bash", "-ec", 'source "$1"; shift; "$@"', "bash", str(HELPER),
         function, payload, BUILD["git_sha"], image, BUILD["artifact_sha256"],
         BUILD["admin_console_sha256"]], capture_output=True, text=True, timeout=12,
    )


@pytest.fixture
def health_server():
    responses = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status, body = responses.pop(0)
            self.send_response(status)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/api/health?lite=true", responses
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.parametrize("image", ["", BUILD["image_digest"]], ids=["tarball", "compose"])
@pytest.mark.parametrize("status,runtime,http_code,ok", [
    ("healthy", {"status": "healthy", "blockers": []}, 200, True),
    ("degraded", {"status": "degraded", "blockers": []}, 200, True),
    ("degraded", {"status": "healthy", "blockers": []}, 200, True),
    ("unhealthy", {"status": "unhealthy", "blockers": [{"required": True}]}, 200, False),
    ("healthy", {"status": "healthy", "blockers": [{"required": True}]}, 200, False),
    ("healthy", {"status": "unhealthy", "blockers": []}, 200, False),
    ("healthy", {"status": "healthy"}, 200, False),
    ("healthy", {"status": "healthy", "blockers": None}, 200, False),
    ("healthy", {}, 200, False),
    (None, {"status": "healthy", "blockers": []}, 200, False),
    ("healthy", {"status": "healthy", "blockers": []}, 503, False),
])
def test_health_gate(health_server, image, status, runtime, http_code, ok):
    url, responses = health_server
    responses.append((http_code, {"status": status, "runtime": runtime, "build": BUILD}))
    result = call("verify_release_health_identity", url, image)
    assert (result.returncode == 0) is ok, result.stderr
    if ok:
        assert json.loads(result.stdout) == BUILD


def test_identity_only_contract_and_retry(health_server):
    url, responses = health_server
    assert call("verify_release_identity_payload", json.dumps({"build": BUILD}), "").returncode == 0
    healthy = {"status": "healthy", "runtime": {"status": "healthy", "blockers": []}, "build": BUILD}
    responses.extend([(200, {**healthy, "status": "unhealthy"}), (200, healthy),
                      (200, {**healthy, "build": {**BUILD, "git_sha": "e" * 40}})])
    assert call("verify_release_health_identity", url, "").returncode != 0
    assert call("verify_release_health_identity", url, "").returncode == 0
    assert call("verify_release_health_identity", url, "").returncode != 0
