"""Keep native scan bytes and receipts in the existing encrypted append-only store."""

from __future__ import annotations

import argparse
import base64
import contextlib
import gzip
import hashlib
import io
import json
import os
import re
import socket
import stat
import subprocess
import tarfile
import tempfile
import time
import urllib.request
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path

RESTIC_SHA256 = "c109579d3a1a4d26094bef5400ac5645fceb1043414c05f51b8fb48272001c72"
HOST = "119.27.178.147"
MAX_BYTES = 512 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}")


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identity(env: dict[str, str]) -> dict:
    if env.get("GITHUB_REPOSITORY") != "xcagi/XCagi" or env.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("archive requires the original main repository")
    if env.get("GITHUB_EVENT_NAME") not in {"schedule", "workflow_dispatch"}:
        raise ValueError("archive requires the original scanner event")
    sha = env.get("GITHUB_SHA", "")
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("invalid source identity")
    values = [env.get(name, "") for name in ("GITHUB_RUN_ID", "GITHUB_RUN_ATTEMPT")]
    if not all(re.fullmatch(r"[1-9][0-9]*", value) for value in values):
        raise ValueError("invalid run identity")
    return {
        "repository": "xcagi/XCagi",
        "source_sha": sha,
        "run_id": values[0],
        "run_attempt": values[1],
    }


def bundle_reports(source: Path, destination: Path, owner: dict) -> dict:
    if source.is_symlink() or not source.is_dir():
        raise ValueError("invalid native report directory")
    files = sorted(source.iterdir())
    if not files or len(files) > 64:
        raise ValueError("invalid native report collection")
    records, total = [], 0
    with (
        destination.open("wb") as target,
        gzip.GzipFile(filename="", fileobj=target, mode="wb", mtime=0) as compressed,
        tarfile.open(fileobj=compressed, mode="w") as archive,
    ):
        for path in files:
            if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", path.name):
                raise ValueError("invalid native report name")
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as stream:
                before = os.fstat(stream.fileno())
                if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES - total:
                    raise ValueError("invalid native report size")
                total += before.st_size
                digest = hashlib.sha256()

                class Reader:
                    def read(self, size):
                        block = stream.read(size)
                        digest.update(block)
                        return block

                info = tarfile.TarInfo("native/" + path.name)
                info.size, info.mode = before.st_size, 0o600
                archive.addfile(info, Reader())
                after = os.fstat(stream.fileno())
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError("native report changed during archiving")
                records.append(
                    {"name": path.name, "size": before.st_size, "sha256": digest.hexdigest()}
                )
        manifest = json.dumps(
            {"schema": "xcagi-native-scan-bundle/v1", **owner, "files": records}, sort_keys=True
        ).encode()
        info = tarfile.TarInfo("bundle-manifest.json")
        info.size, info.mode = len(manifest), 0o600
        archive.addfile(info, io.BytesIO(manifest))
    destination.chmod(0o600)
    if destination.stat().st_size > MAX_BYTES:
        raise ValueError("native bundle exceeds transport limit")
    return {"bundle_sha256": file_sha256(destination), "bundle_bytes": destination.stat().st_size}


@contextlib.contextmanager
def transport(folder: Path, env: dict[str, str]):
    key = env.get("XCAGI_EVIDENCE_SSH_KEY", "")
    known = env.get("XCAGI_EVIDENCE_KNOWN_HOSTS", "")
    if not key.startswith("-----BEGIN OPENSSH PRIVATE KEY-----"):
        raise ValueError("missing archive identity")
    lines = known.strip().splitlines()
    if not lines or any(len(line.split()) != 3 or line.split()[0] != HOST for line in lines):
        raise ValueError("missing original host trust")
    for name, value in (("key", key), ("known_hosts", known)):
        path = folder / name
        path.write_text(value.rstrip() + "\n")
        path.chmod(0o600)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    command = [
        "ssh",
        "-F",
        "/dev/null",
        "-i",
        str(folder / "key"),
        "-N",
        "-o",
        "BatchMode=yes",
        "-o",
        "IdentitiesOnly=yes",
        "-o",
        "IdentityAgent=none",
        "-o",
        "ConnectTimeout=15",
        "-o",
        "StrictHostKeyChecking=yes",
        "-o",
        "GlobalKnownHostsFile=/dev/null",
        "-o",
        "UserKnownHostsFile=" + str(folder / "known_hosts"),
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=2",
        "-L",
        f"127.0.0.1:{port}:127.0.0.1:18174",
        "xcagi-evidence-tunnel@" + HOST,
    ]
    child_env = {k: env[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in env}
    with tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=errors, env=child_env)
        try:
            for _ in range(150):
                if process.poll() is not None:
                    raise RuntimeError("archive transport unavailable")
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise TimeoutError("archive transport not ready")
            yield f"http://127.0.0.1:{port}"
        finally:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


class Client:
    def __init__(self, executable: Path, base: str, folder: Path, env: dict[str, str]):
        if file_sha256(executable) != RESTIC_SHA256:
            raise ValueError("archive client does not match its approved digest")
        password = env.get("XCAGI_EVIDENCE_REST_PASSWORD", "")
        encryption = env.get("XCAGI_EVIDENCE_REPOSITORY_PASSWORD", "")
        if not password or not encryption:
            raise ValueError("missing archive credentials")
        self.executable, self.base, self.password = executable, base, password
        self.env = {k: env[k] for k in ("PATH", "LANG", "LC_ALL", "TMPDIR") if k in env}
        self.env.update(
            RESTIC_REPOSITORY="rest:" + base + "/xcagi/",
            RESTIC_REST_USERNAME="xcagi",
            RESTIC_REST_PASSWORD=password,
            RESTIC_PASSWORD=encryption,
            RESTIC_CACHE_DIR=str(folder / "cache"),
        )

    def run(self, *args, data=None, output=None) -> bytes:
        result = subprocess.run(
            [str(self.executable), *args],
            env=self.env,
            stdin=data,
            stdout=output or subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=180,
        )
        if result.returncode:
            raise RuntimeError("private archive operation failed")
        return result.stdout or b""

    def backup(self, path: Path, name: str, tags: list[str]) -> str:
        arguments = [
            "backup",
            "--stdin",
            "--stdin-filename",
            name,
            "--host",
            "github-actions",
            "--json",
        ]
        for tag in tags:
            arguments.extend(("--tag", tag))
        with path.open("rb") as source:
            result = self.run(*arguments, data=source)
        summaries = [
            r for r in map(json.loads, result.splitlines()) if r.get("message_type") == "summary"
        ]
        if len(summaries) != 1 or not HEX.fullmatch(summaries[0].get("snapshot_id", "")):
            raise ValueError("archive backup receipt missing")
        return summaries[0]["snapshot_id"]

    def verify_bytes(self, snapshot: str, name: str, path: Path, size: int, digest: str):
        if not HEX.fullmatch(snapshot) or not HEX.fullmatch(digest) or not 0 < size <= MAX_BYTES:
            raise ValueError("invalid archive reference")
        with path.open("wb") as target:
            self.run("dump", snapshot, name, output=target)
        path.chmod(0o600)
        if path.stat().st_size != size or file_sha256(path) != digest:
            raise ValueError("private archive readback mismatch")

    def server_time(self, snapshot: str):
        if not HEX.fullmatch(snapshot):
            raise ValueError("invalid archive snapshot")
        auth = "Basic " + base64.b64encode(("xcagi:" + self.password).encode()).decode()
        request = urllib.request.Request(
            self.base + "/xcagi/snapshots/" + snapshot, headers={"Authorization": auth}
        )

        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *args, **kwargs):
                return None

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=15) as response:
            encrypted = response.read(1024 * 1024 + 1)
            if (
                response.status != 200
                or len(encrypted) > 1024 * 1024
                or hashlib.sha256(encrypted).hexdigest() != snapshot
            ):
                raise ValueError("server snapshot identity mismatch")
            observed = parsedate_to_datetime(response.headers["Date"])
            if observed.tzinfo is None:
                raise ValueError("server clock missing timezone")
            return observed.astimezone(UTC)


def snapshots(client: Client, tags: list[str], kind: str) -> list[dict]:
    # One comma-separated filter requires every tag; separate filters are alternatives.
    rows = json.loads(client.run("snapshots", "--json", "--tag", ",".join(tags + ["kind:" + kind])))
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError("original archive identity requires reconciliation")
    if rows and (not isinstance(rows[0], dict) or not HEX.fullmatch(rows[0].get("id", ""))):
        raise ValueError("invalid private snapshot identity")
    return rows


def verify_existing(client: Client, row: dict, owner: dict, metadata: dict, folder: Path):
    raw = client.run("dump", row["id"], "archive-receipt.json")
    if len(raw) > 16384:
        raise ValueError("private receipt exceeds bound")

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("ambiguous private receipt")
        return result

    receipt = json.loads(raw, object_pairs_hook=unique)
    fields = {
        "schema",
        *owner,
        *metadata,
        "snapshot_id",
        "server_verified_at",
        "minimum_retained_until",
        "retention",
        "expires_at",
        "timestamp_authority",
    }
    if (
        not isinstance(receipt, dict)
        or set(receipt) != fields
        or any(receipt.get(k) != v for k, v in {**owner, **metadata}.items())
    ):
        raise ValueError("original archive receipt does not match")
    if (
        receipt.get("schema") != "xcagi-private-security-archive/v1"
        or receipt.get("retention") != "indefinite"
        or receipt.get("expires_at") is not None
        or receipt.get("timestamp_authority")
        != "authenticated_server_http_date_after_verified_upload"
    ):
        raise ValueError("invalid private retention receipt")
    observed = datetime.fromisoformat(receipt["server_verified_at"])
    minimum = datetime.fromisoformat(receipt["minimum_retained_until"])
    if observed.tzinfo is None or minimum < observed + timedelta(days=120):
        raise ValueError("private retention window is insufficient")
    client.verify_bytes(
        receipt["snapshot_id"],
        "security-evidence.tar.gz",
        folder / "existing-readback",
        metadata["bundle_bytes"],
        metadata["bundle_sha256"],
    )
    if client.server_time(receipt["snapshot_id"]) < observed:
        raise ValueError("archive server clock requires reconciliation")


def archive_reports(source: Path, restic: Path, env: dict[str, str]):
    owner = identity(env)
    tags = [
        "gha-repository:" + owner["repository"],
        "gha-run:" + owner["run_id"],
        "gha-attempt:" + owner["run_attempt"],
        "gha-source:" + owner["source_sha"],
    ]
    with tempfile.TemporaryDirectory(prefix="xcagi-private-evidence-") as temporary:
        folder = Path(temporary)
        bundle = folder / "security-evidence.tar.gz"
        metadata = bundle_reports(source, bundle, owner)
        with transport(folder, env) as base:
            client = Client(restic, base, folder, env)
            existing = snapshots(client, tags, "receipt")
            if existing:
                verify_existing(client, existing[0], owner, metadata, folder)
                return
            pending = snapshots(client, tags, "bundle")
            snapshot = (
                pending[0]["id"]
                if pending
                else client.backup(bundle, "security-evidence.tar.gz", tags + ["kind:bundle"])
            )
            client.verify_bytes(
                snapshot,
                "security-evidence.tar.gz",
                folder / "readback",
                **{"size": metadata["bundle_bytes"], "digest": metadata["bundle_sha256"]},
            )
            observed = client.server_time(snapshot)
            receipt = {
                "schema": "xcagi-private-security-archive/v1",
                **owner,
                **metadata,
                "snapshot_id": snapshot,
                "server_verified_at": observed.isoformat(),
                "minimum_retained_until": (observed + timedelta(days=120)).isoformat(),
                "retention": "indefinite",
                "expires_at": None,
                "timestamp_authority": "authenticated_server_http_date_after_verified_upload",
            }
            path = folder / "archive-receipt.json"
            path.write_text(json.dumps(receipt, sort_keys=True) + "\n")
            path.chmod(0o600)
            receipt_id = client.backup(path, "archive-receipt.json", tags + ["kind:receipt"])
            client.verify_bytes(
                receipt_id,
                "archive-receipt.json",
                folder / "receipt-readback",
                path.stat().st_size,
                file_sha256(path),
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reports-dir", required=True, type=Path)
    parser.add_argument("--restic", required=True, type=Path)
    args = parser.parse_args()
    try:
        archive_reports(args.reports_dir, args.restic.resolve(), dict(os.environ))
    except (OSError, ValueError, TypeError, KeyError, RuntimeError, subprocess.SubprocessError):
        # Native reports, archive IDs, secrets and subprocess diagnostics stay private.
        print("Private security archive was not verified")
        return 1
    print("Private security archive verified")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
