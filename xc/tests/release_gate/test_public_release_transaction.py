"""Exercise interrupted website/OTA releases with separate processes and real files."""

import json
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts/package"
TRANSACTION = SCRIPTS / "public_release_transaction.py"
POINTERS = (
    "official/manifest.json",
    "official/download-release.json",
    "stable/download-release.json",
    "website/download-release.json",
)

# Kill after the real replace, fsync and readback, before control returns to the
# transaction. The same hook also works when the operation is a recovery.
KILL_AFTER_WRITE = """
import os, runpy, signal, sys
from pathlib import Path

script, limit = sys.argv[1:3]
sys.argv = [script, *sys.argv[3:]]
sys.path.insert(0, str(Path(script).parent))
import public_release_pointer

replace = public_release_pointer._replace
writes = 0
def interrupted(path, data):
    global writes
    replace(path, data)
    writes += 1
    if writes == int(limit):
        os.kill(os.getpid(), signal.SIGKILL)

public_release_pointer._replace = interrupted
runpy.run_path(script, run_name="__main__")
"""


def read_targets(targets):
    return [path.read_bytes() if path.exists() else None for path in targets]


def make_consumers(tmp_path):
    targets = [tmp_path / name for name in POINTERS]
    for index, path in enumerate(targets):
        path.parent.mkdir(parents=True, exist_ok=True)
        if index != 0:  # A new version's official manifest may not yet exist.
            path.write_bytes(f'{{ "previous": {index} }}\r\n'.encode())
    return targets


def candidate(tmp_path, run, version, targets):
    incoming = tmp_path / ".xcagi-promotion" / run
    incoming.mkdir(parents=True)
    for name in {path.name for path in targets}:
        record = {"version": version, "consumer_file": name}
        (incoming / name).write_text(json.dumps(record) + "\n")
    (incoming / "targets").write_text("".join(f"{target}\n" for target in targets))
    return incoming


def expected(incoming, targets):
    return [(incoming / target.name).read_bytes() for target in targets]


def command(incoming, *, recover=False, kill_after=None):
    args = [sys.executable]
    if kill_after is not None:
        args.extend(("-c", KILL_AFTER_WRITE))
    args.append(str(TRANSACTION))
    if kill_after is not None:
        args.append(str(kill_after))
    lock = incoming.parents[1] / "lock"
    args.extend(("--incoming", str(incoming), "--publication-lock", str(lock)))
    if recover:
        args.append("--recover-only")
    else:
        args.extend(("--targets-file", str(incoming / "targets")))
    return args


def run(incoming, *, reply=b"", recover=False, kill_after=None):
    return subprocess.run(
        command(incoming, recover=recover, kill_after=kill_after),
        input=reply,
        capture_output=True,
        timeout=10,
    )


class TestPublicReleaseTransaction(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def awaiting_commit(self, incoming):
        proc = subprocess.Popen(
            command(incoming), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE
        )

        def close():
            if proc.poll() is None:
                proc.kill()
                proc.communicate(timeout=10)

        self.addCleanup(close)
        self.assertTrue(
            select.select([proc.stdout], [], [], 10)[0], "publisher did not reach readback"
        )
        self.assertEqual(proc.stdout.readline(), b"PROMOTED\n")
        return proc

    def test_retry_restores_original_baseline_after_each_possible_promotion(self):
        for kill_after in range(1, len(POINTERS) + 1):
            with self.subTest(kill_after=kill_after):
                self.check_interrupted_attempt(self.root / str(kill_after), kill_after)

    def check_interrupted_attempt(self, tmp_path, kill_after):
        consumers = make_consumers(tmp_path)
        old = read_targets(consumers)
        interrupted = candidate(tmp_path, "101-1", "v1", consumers)
        new = expected(interrupted, consumers)
        result = run(interrupted, kill_after=kill_after)
        assert result.returncode == -signal.SIGKILL, result.stderr
        partial = read_targets(consumers)
        assert all(value in (old[i], new[i]) for i, value in enumerate(partial))
        assert sum(value == new[i] for i, value in enumerate(partial)) == kill_after

        # Reproduce #766: another attempt also fails, this time after all writes.
        retry = candidate(tmp_path, "101-2", "v1", consumers)
        result = run(retry)  # EOF stands for loss of the runner during public readback.
        assert result.returncode != 0
        assert result.stdout == b"PROMOTED\n", result.stderr
        assert read_targets(consumers) == old

        next_run = candidate(tmp_path, "202-1", "v2", consumers)
        result = run(next_run, reply=b"COMMIT\n")
        assert result.returncode == 0, result.stderr
        assert read_targets(consumers) == expected(next_run, consumers)
        assert run(retry, recover=True).returncode == 0
        assert read_targets(consumers) == expected(next_run, consumers)

    def test_recovery_survives_a_second_hard_kill(self):
        tmp_path = self.root
        consumers = make_consumers(tmp_path)
        interrupted = candidate(tmp_path, "101-1", "v1", consumers)
        recovery = candidate(tmp_path, "202-1", "v2", consumers)
        old = read_targets(consumers)
        assert run(interrupted, kill_after=len(consumers)).returncode == -signal.SIGKILL

        result = run(recovery, recover=True, kill_after=2)
        assert result.returncode == -signal.SIGKILL, result.stderr
        partial = read_targets(consumers)
        assert sum(value == old[i] for i, value in enumerate(partial)) == 2
        for _ in range(2):
            result = run(recovery, recover=True)
            assert result.returncode == 0, result.stderr
            assert read_targets(consumers) == old

    def test_foreign_bytes_block_recovery_and_new_candidate_until_resolved(self):
        tmp_path = self.root
        consumers = make_consumers(tmp_path)
        interrupted = candidate(tmp_path, "101-1", "v1", consumers)
        retry = candidate(tmp_path, "202-1", "v2", consumers)
        old = read_targets(consumers)
        assert run(interrupted, kill_after=len(consumers)).returncode == -signal.SIGKILL
        foreign = consumers[-1]
        foreign.write_bytes(b'{"version":"independent publisher"}\n')
        for recover in (True, False):
            result = run(retry, recover=recover, reply=b"COMMIT\n")
            assert result.returncode != 0
            assert b"PROMOTED" not in result.stdout
            assert foreign.read_bytes() == b'{"version":"independent publisher"}\n'
            assert all(
                path.read_bytes() != (retry / path.name).read_bytes()
                for path in consumers
                if path.exists()
            )

        # Restore only our test's foreign write; recovery should still have its journal.
        foreign.write_bytes((interrupted / foreign.name).read_bytes())
        result = run(retry, recover=True)
        assert result.returncode == 0, result.stderr
        assert read_targets(consumers) == old

    def test_competing_candidate_cannot_recover_or_commit_live_publisher(self):
        tmp_path = self.root
        consumers = make_consumers(tmp_path)
        first = candidate(tmp_path, "101-1", "v1", consumers)
        second = candidate(tmp_path, "202-1", "v2", consumers)
        proc = self.awaiting_commit(first)
        for recover in (True, False):
            result = run(second, recover=recover, reply=b"COMMIT\n")
            assert result.returncode != 0
            assert read_targets(consumers) == expected(first, consumers)
        _, stderr = proc.communicate(b"COMMIT\n", timeout=10)
        assert proc.returncode == 0, stderr
        assert read_targets(consumers) == expected(first, consumers)

    def test_commit_rechecks_every_consumer_after_public_readback(self):
        tmp_path = self.root
        consumers = make_consumers(tmp_path)
        first = candidate(tmp_path, "101-1", "v1", consumers)
        proc = self.awaiting_commit(first)
        foreign = consumers[-1]
        foreign.write_bytes(b'{"version":"changed during readback"}\n')
        _, stderr = proc.communicate(b"COMMIT\n", timeout=10)
        assert proc.returncode != 0, stderr
        assert foreign.read_bytes() == b'{"version":"changed during readback"}\n'
        assert run(first, recover=True).returncode != 0

    def test_changed_target_set_recovers_even_retired_old_paths(self):
        tmp_path = self.root
        consumers = make_consumers(tmp_path)
        old = read_targets(consumers)
        interrupted = candidate(tmp_path, "101-1", "v1", consumers)
        assert run(interrupted, kill_after=len(consumers)).returncode == -signal.SIGKILL

        new_official = tmp_path / "next-version" / "manifest.json"
        new_official.parent.mkdir()
        next_consumers = [new_official, consumers[2]]
        retry = candidate(tmp_path, "202-1", "v2", next_consumers)
        result = run(retry, reply=b"COMMIT\n")
        assert result.returncode == 0, result.stderr
        assert read_targets(next_consumers) == expected(retry, next_consumers)
        assert read_targets([consumers[0], consumers[1], consumers[3]]) == [old[0], old[1], old[3]]

    def test_recovery_verifies_configured_alias_still_reaches_original_site(self):
        consumers = make_consumers(self.root)
        original_site = consumers[-1].parent
        live_site = self.root / "current"
        live_site.symlink_to(original_site, target_is_directory=True)
        targets = [*consumers, live_site / consumers[-1].name]
        old = read_targets(targets)
        interrupted = candidate(self.root, "101-1", "v1", targets)
        recovery = candidate(self.root, "202-1", "v2", targets)
        result = run(interrupted, kill_after=len(consumers))
        assert result.returncode == -signal.SIGKILL, result.stderr
        assert read_targets(targets) == expected(interrupted, targets)

        another_site = self.root / "another-site"
        another_site.mkdir()
        live_site.unlink()
        live_site.symlink_to(another_site, target_is_directory=True)
        assert run(recovery, recover=True).returncode != 0
        assert not targets[-1].exists()
        assert read_targets(consumers) == expected(interrupted, consumers)

        live_site.unlink()
        live_site.symlink_to(original_site, target_is_directory=True)
        result = run(recovery, recover=True)
        assert result.returncode == 0, result.stderr
        assert read_targets(targets) == old


if __name__ == "__main__":
    unittest.main()
