"""Original native bytes remain private across interrupted archival and readback."""

import contextlib
import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/security/private_scan_archive.py"


@pytest.fixture
def archive():
    spec = importlib.util.spec_from_file_location("private_scan_archive", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env():
    return {
        "GITHUB_REPOSITORY": "xcagi/XCagi",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "1",
    }


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "private"
    path.mkdir(mode=0o700)
    (path / "gitleaks.json").write_bytes('{"private-marker":"original bytesé"}\r\n'.encode())
    (path / "trivy.log").write_bytes(b"private-marker\x00original log\r\n")
    return path


def test_archive_is_deterministic_and_preserves_every_original_byte(archive, env, source, tmp_path):
    owner = archive.identity(env)
    first, second = tmp_path / "first.tar.gz", tmp_path / "second.tar.gz"
    assert archive.bundle_reports(source, first, owner) == archive.bundle_reports(
        source, second, owner
    )
    with tarfile.open(first) as packed:
        manifest = json.load(packed.extractfile("bundle-manifest.json"))
        assert {key: manifest[key] for key in owner} == owner
        for record in manifest["files"]:
            original = (source / record["name"]).read_bytes()
            restored = packed.extractfile("native/" + record["name"]).read()
            assert original == restored
            assert len(restored) == record["size"]
            assert hashlib.sha256(restored).hexdigest() == record["sha256"]
    assert first.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("kind", ["symlink", "fifo", "directory", "oversize"])
def test_unsupported_native_entries_are_not_followed_or_truncated(archive, env, tmp_path, kind):
    source = tmp_path / "native"
    source.mkdir()
    target = source / "report.json"
    if kind == "symlink":
        original = tmp_path / "original"
        original.write_bytes(b"private-marker")
        target.symlink_to(original)
    elif kind == "fifo":
        os.mkfifo(target)
    elif kind == "directory":
        target.mkdir()
    else:
        archive.MAX_BYTES = 100
        target.write_bytes(b"x" * 101)
    with pytest.raises((OSError, ValueError)):
        archive.bundle_reports(source, tmp_path / "bundle.tar.gz", archive.identity(env))


@pytest.mark.parametrize(
    "change",
    [
        {"GITHUB_REF": "refs/heads/other"},
        {"GITHUB_REPOSITORY": "foreign/repo"},
        {"GITHUB_EVENT_NAME": "pull_request"},
        {"GITHUB_RUN_ATTEMPT": "0"},
        {"GITHUB_SHA": "short"},
    ],
)
def test_only_original_main_scan_identity_is_accepted(archive, env, change):
    with pytest.raises(ValueError):
        archive.identity({**env, **change})


@pytest.fixture
def backend(archive, monkeypatch):
    records = {}
    state = {"lose_bundle_ack": False}

    class Client(archive.Client):
        def __init__(self, *args):
            pass

        def run(self, *args, data=None, output=None):
            if args[0] == "snapshots":
                wanted = set(args[-1].split(","))
                return json.dumps(
                    [{"id": key} for key, row in records.items() if wanted <= set(row["tags"])]
                ).encode()
            assert args[0] == "dump"
            row = records[args[1]]
            assert row["name"] == args[2]
            if output:
                output.write(row["bytes"])
                return b""
            return row["bytes"]

        def backup(self, path, name, tags):
            raw = path.read_bytes()
            key = hashlib.sha256(str(len(records)).encode() + raw).hexdigest()
            records[key] = {"bytes": raw, "tags": tags, "name": name}
            if state["lose_bundle_ack"] and name == "security-evidence.tar.gz":
                state["lose_bundle_ack"] = False
                raise RuntimeError("synthetic transport interrupted after commit")
            return key

        def server_time(self, snapshot):
            assert snapshot in records
            return datetime(2026, 12, 11, tzinfo=UTC)

    @contextlib.contextmanager
    def transport(*args):
        yield "synthetic-only"

    monkeypatch.setattr(archive, "Client", Client)
    monkeypatch.setattr(archive, "transport", transport)
    return records, state


def test_private_receipt_and_original_bundle_reconcile_lost_upload_ack(
    archive, backend, source, env
):
    records, state = backend
    state["lose_bundle_ack"] = True
    with pytest.raises(RuntimeError):
        archive.archive_reports(source, Path("synthetic-only"), env)
    (original_snapshot,) = records
    original_bytes = records[original_snapshot]["bytes"]
    archive.archive_reports(source, Path("synthetic-only"), env)
    assert len(records) == 2 and records[original_snapshot]["bytes"] == original_bytes
    receipt = next(
        json.loads(row["bytes"])
        for row in records.values()
        if row["name"] == "archive-receipt.json"
    )
    assert receipt["snapshot_id"] == original_snapshot
    assert receipt["minimum_retained_until"] == "2027-04-10T00:00:00+00:00"
    assert receipt["expires_at"] is None and receipt["retention"] == "indefinite"
    archive.archive_reports(source, Path("synthetic-only"), env)
    assert len(records) == 2
    (source / "trivy.log").write_bytes(b"changed bytes")
    with pytest.raises(ValueError, match="does not match"):
        archive.archive_reports(source, Path("synthetic-only"), env)
    assert len(records) == 2 and records[original_snapshot]["bytes"] == original_bytes


def test_failed_readback_cannot_create_a_verified_private_receipt(archive, backend, source, env):
    records, _ = backend
    archive.archive_reports(source, Path("synthetic-only"), env)
    original = next(row for row in records.values() if row["name"] == "security-evidence.tar.gz")
    original["bytes"] = b"corrupt"
    with pytest.raises(ValueError, match="readback mismatch"):
        archive.archive_reports(source, Path("synthetic-only"), env)
    assert len(records) == 2


def test_archive_cli_failure_does_not_disclose_raw_reports_or_credentials(source, env):
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--reports-dir",
            str(source),
            "--restic",
            str(source / "missing-client"),
        ],
        env={**env, "PATH": os.environ["PATH"]},
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == 1
    assert result.stdout == b"Private security archive was not verified\n"
    assert not result.stderr and b"private-marker" not in result.stdout
