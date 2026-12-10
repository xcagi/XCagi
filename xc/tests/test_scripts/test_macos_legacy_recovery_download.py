"""Recovery archives resume with real curl and promote only after pinned hashing."""

import hashlib
import importlib.util
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import pytest


@pytest.fixture
def recovery():
    path = Path(__file__).resolve().parents[2] / "scripts/package/prepare-macos-legacy-recovery.py"
    spec = importlib.util.spec_from_file_location("legacy_recovery_download", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_valid_cached_archive_does_not_download(tmp_path, monkeypatch, recovery):
    archive = tmp_path / "old.zip"
    archive.write_bytes(b"verified")
    monkeypatch.setattr(recovery.subprocess, "run", lambda *a, **k: pytest.fail("network called"))
    recovery.prepare_archive(archive, hashlib.sha256(b"verified").hexdigest(), "https://unused")


def test_interruption_preserves_partial_then_real_curl_resumes(tmp_path, monkeypatch, recovery):
    payload = b"pinned-recovery-archive" * 1000
    archive = tmp_path / "old.zip"
    archive.write_bytes(b"original archive")
    partial = archive.with_suffix(".download")
    real_run = subprocess.run

    def interrupted(command, **kwargs):
        partial.write_bytes(payload[:1234])
        raise subprocess.CalledProcessError(28, command)

    monkeypatch.setattr(recovery.subprocess, "run", interrupted)
    with pytest.raises(subprocess.CalledProcessError):
        recovery.prepare_archive(archive, hashlib.sha256(payload).hexdigest(), "https://unused")
    assert archive.read_bytes() == b"original archive"
    assert partial.read_bytes() == payload[:1234]
    monkeypatch.setattr(recovery.subprocess, "run", real_run)
    ranges = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            value = self.headers.get("Range")
            ranges.append(value)
            assert value == "bytes=1234-"
            self.send_response(206)
            self.send_header("Content-Range", f"bytes 1234-{len(payload) - 1}/{len(payload)}")
            self.send_header("Content-Length", str(len(payload) - 1234))
            self.end_headers()
            self.wfile.write(payload[1234:])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        recovery.prepare_archive(
            archive,
            hashlib.sha256(payload).hexdigest(),
            f"http://127.0.0.1:{server.server_port}/old.zip",
        )
    finally:
        server.shutdown()
        server.server_close()
        worker.join(5)
    assert ranges == ["bytes=1234-"]
    assert archive.read_bytes() == payload
    assert not partial.exists()


def test_mismatched_archive_is_retained_without_promotion(tmp_path, monkeypatch, recovery):
    archive = tmp_path / "old.zip"
    archive.write_bytes(b"original")
    partial = archive.with_suffix(".download")

    def download(*args, **kwargs):
        partial.write_bytes(b"corrupt")

    monkeypatch.setattr(recovery.subprocess, "run", download)
    with pytest.raises(RuntimeError, match="SHA256 mismatch"):
        recovery.prepare_archive(archive, hashlib.sha256(b"expected").hexdigest(), "https://unused")
    assert archive.read_bytes() == b"original"
    rejected = partial.with_name(
        partial.name + ".rejected-" + hashlib.sha256(b"corrupt").hexdigest()
    )
    assert rejected.read_bytes() == b"corrupt"
    assert not partial.exists()


@pytest.mark.parametrize("range_supported", [True, False])
def test_bad_prefix_or_unsupported_range_can_recover_with_real_curl(
    tmp_path, monkeypatch, recovery, range_supported
):
    payload = b"pinned-recovery-archive" * 1000
    archive = tmp_path / "old.zip"
    archive.write_bytes(b"original archive")
    partial = archive.with_suffix(".download")
    prefix = b"bad" * 411
    partial.write_bytes(prefix)
    ranges = []
    real_run = subprocess.run

    def no_wait(command, **kwargs):
        # Keep real curl/HTTP/Range behavior; avoid transport retry sleeps in tests.
        command = list(command)
        command[command.index("--retry") + 1] = "0"
        return real_run(command, **kwargs)

    monkeypatch.setattr(recovery.subprocess, "run", no_wait)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            value = self.headers.get("Range")
            ranges.append(value)
            start = int(value.removeprefix("bytes=").removesuffix("-")) if value else 0
            if value and range_supported:
                self.send_response(206)
                self.send_header(
                    "Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}"
                )
            else:
                start = 0
                self.send_response(200)
            self.send_header("Content-Length", str(len(payload) - start))
            self.end_headers()
            self.wfile.write(payload[start:])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    url = f"http://127.0.0.1:{server.server_port}/old.zip"
    digest = hashlib.sha256(payload).hexdigest()
    try:
        if range_supported:
            with pytest.raises(RuntimeError, match="SHA256 mismatch"):
                recovery.prepare_archive(archive, digest, url)
            assert archive.read_bytes() == b"original archive"
            assert not partial.exists()
            recovery.prepare_archive(archive, digest, url)
        else:
            recovery.prepare_archive(archive, digest, url)
    finally:
        server.shutdown()
        server.server_close()
        worker.join(5)
    assert archive.read_bytes() == payload
    assert ranges == [f"bytes={len(prefix)}-", None]
    rejected = list(tmp_path.glob("*.download.rejected-*"))
    assert len(rejected) == 1
    expected = prefix + payload[len(prefix) :] if range_supported else prefix
    assert rejected[0].read_bytes() == expected
    assert rejected[0].name.endswith(hashlib.sha256(expected).hexdigest())
