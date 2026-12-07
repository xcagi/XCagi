"""Exercise the release health gate over actual loopback HTTP, without deployment."""
import json
import os
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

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

@pytest.mark.parametrize("mode", ["compose", "systemd"])
@pytest.mark.parametrize("result", ["retry", "blocked", "wrong_sha", "missing_identity"])
def test_restored_service_checks_previous_release(health_server, mode, result):
    url, replies = health_server
    healthy = {"status": "healthy", "runtime": {"status": "healthy", "blockers": []}, "build": BUILD}
    blocked = {**healthy, "runtime": {"status": "unhealthy", "blockers": ["scheduler"]}}
    restore = {"retry": healthy, "blocked": blocked, "wrong_sha": {
        **healthy, "build": {**BUILD, "git_sha": "e" * 40}
    }}.get(result)
    if restore:
        replies.extend([(200, blocked), (200, restore)])
    source = (HELPER.parents[1] / "fhd-apply-release-compose.sh").read_text()
    func = re.search(r"^rollback_" + mode + r"\(\) \{\n.*?^\}", source, re.M | re.S).group()
    # Exercise the deployed rollback functions. Containers/process control are
    # substitutes; the retry loop, health transport and receipt validation are real.
    script = "\n".join([
        'set -eu', 'source "$1"', 'autonomy_evaluate_action() { return 0; }',
        'docker() { return 0; }', 'systemctl() { return 0; }', 'log() { :; }',
        'COMPOSE_OPTS=() FHD_API_IMAGE=fixture FHD_GIT_SHA=candidate',
        func,
        'if rollback_' + mode + ' "$2"; then exit 0; else exit $?; fi',
    ])
    env = {**os.environ, "HEALTH_PORT": str(urlsplit(url).port),
           "FHD_HEALTH_RETRIES": "2", "FHD_HEALTH_INTERVAL": "0",
           "PREV_GIT_SHA": BUILD["git_sha"], "PREV_ARTIFACT_SHA256": BUILD["artifact_sha256"],
           "PREV_ADMIN_CONSOLE_SHA256": "" if result == "missing_identity" else BUILD["admin_console_sha256"]}
    run = subprocess.run(["bash", "-c", script, "bash", str(HELPER), BUILD["image_digest"]],
                         env=env, capture_output=True, text=True, timeout=12)
    assert (run.returncode == 0) is (result == "retry"), run.stderr
    assert not replies
