"""Run the protected publisher's actual Bash step against a local transport."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = ROOT / ".github/workflows/publish-release.yml"

# Execute the remote commands locally. The transport never opens a network socket.
LOCAL_TRANSPORT = """#!/usr/bin/env python3
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

args = sys.argv[1:]
tool = Path(sys.argv[0]).name
server = Path(os.environ["TEST_SERVER"])
if tool in ("ssh", "scp"):
    key = Path(args[args.index("-i") + 1])
    assert key.is_file() and key.stat().st_mode & 0o777 == 0o600
    assert key.parent.parent == Path(os.environ["RUNNER_TEMP"])
    assert key.read_text() == "local-test" + chr(10)
    assert "SERVER_SSH_KEY" not in os.environ
if tool == "ssh":
    if os.environ.get("STOP_PUBLISH") == "1":
        import signal
        os.kill(os.getppid(), signal.SIGTERM)
        sys.exit(0)
    host = args.index("root@local-test")
    remote_command, = args[host + 1:]
    if remote_command.startswith("test -d") and "-n" not in args[:host]:
        # OpenSSH may read ahead from the workflow's target enumeration pipe.
        sys.stdin.buffer.read()
    os.execlp("bash", "bash", "-c", remote_command)
elif tool == "scp":
    while args[0] in ("-o", "-i"):
        del args[:2]
    dest = Path(args.pop().removeprefix("root@local-test:"))
    for source in args:
        shutil.copy(source, dest)
elif tool == "rsync":
    import shlex
    command = shlex.split(args[args.index("-e") + 1])
    key = Path(command[command.index("-i") + 1])
    assert key.resolve().parent.parent == Path(os.environ["RUNNER_TEMP"])
    assert key.read_text() == "local-test" + chr(10)
    incoming = Path(args[-1].removeprefix("root@local-test:"))
    shutil.copytree(args[-2], incoming)
    failure = os.environ.get("CORRUPT_UPLOAD", "")
    installer = incoming / "installer.zip"
    if failure == "wrong":
        installer.write_bytes(bytes(installer.stat().st_size))
    elif failure == "short":
        installer.write_bytes(installer.read_bytes()[:-1])
    elif failure == "missing":
        installer.unlink()
    elif failure == "extra":
        (incoming / "unexpected.zip").write_bytes(b"unexpected")
elif tool == "curl":
    url = urlsplit(args[-1])
    assert url.hostname == "xiu-ci.com"
    public_path = url.path.lstrip("/")
    if public_path.startswith("releases/stable/"):
        public_path = "update/" + public_path
    if "/enterprise/" in url.path:
        assert url.path.startswith("/releases/stable/"), "publisher must not download installer bodies"
        assert url.path.endswith(("/latest.yml", "/latest-mac.yml"))
        if os.environ.get("FAIL_FEED") == "1":
            sys.stdout.buffer.write(b"wrong stable feed")
            sys.exit(0)
        sys.stdout.buffer.write((server / public_path).read_bytes())
        sys.exit(0)
    assert url.path.endswith(("/download-release.json", "/manifest.json"))
    if url.path == "/download-release.json":
        path = Path(os.environ["FIRST_SITE"]) / "download-release.json"
    else:
        path = server / public_path
    if url.path == "/releases/stable/download-release.json" and os.environ.get("STALE_STABLE_POINTER"):
        (server / "stable-pointer-seen-at-readback").write_bytes(path.read_bytes())
        sys.stdout.buffer.write(Path(os.environ["STALE_STABLE_POINTER"]).read_bytes())
        sys.exit(0)
    if url.path.endswith("/manifest.json") and os.environ["FAIL_READBACK"] == "1":
        (server / "manifest-seen-at-readback").write_bytes(path.read_bytes())
        sys.stdout.buffer.write(b"wrong public manifest")
    else:
        sys.stdout.buffer.write(path.read_bytes())
elif tool == "gh":
    os.execlp("git", "git", "hash-object", "xc/config/download_release.json")
elif tool != "ssh-keyscan":
    sys.exit("unexpected transport")
"""


def publish_step(name):
    steps = yaml.safe_load(WORKFLOW.read_text())["jobs"]["publish"]["steps"]
    return next(step for step in steps if step.get("name") == name)


class TestPublishHandshake(unittest.TestCase):
    def test_failed_public_readback_then_retry_with_multiple_websites(self):
        with tempfile.TemporaryDirectory() as folder:
            workspace = Path(folder)
            server = workspace / "www"
            sites = [workspace / "官网 门户", workspace / "partner"]
            official = server / "xcagi-v1.2.3.4"
            targets = [
                official / "manifest.json",
                official / "download-release.json",
                server / "update/releases/stable/download-release.json",
                server / "update/releases/stable/manifest.json",
                server / "update/releases/stable/enterprise/latest.yml",
                server / "update/releases/stable/enterprise/latest-mac.yml",
            ]
            for site in sites:
                targets.extend(
                    directory / "download-release.json"
                    for directory in (site, site / "MODstore_deploy/market/public")
                )
            originals = {}
            for index, target in enumerate(targets):
                target.parent.mkdir(parents=True, exist_ok=True)
                originals[target] = f'{{"previous":{index}}}\n'.encode()
                target.write_bytes(originals[target])

            (workspace / "xc").symlink_to(ROOT / "xc", target_is_directory=True)
            stage = workspace / "stage"
            version_dir = stage / official.name
            enterprise = version_dir / "enterprise"
            enterprise.mkdir(parents=True)
            (enterprise / "installer.zip").write_bytes(b"accepted bytes")
            (enterprise / "installer.zip").chmod(0o600)
            existing = official / "enterprise/existing.zip"
            existing.parent.mkdir()
            existing.write_bytes(b"already published")
            existing.chmod(0o600)
            existing_stat = existing.stat()
            (enterprise / existing.name).write_bytes(existing.read_bytes())
            (stage / "download-release.json").write_bytes(b'{"release":"candidate"}\n')
            import json
            sig = "ed25519:" + "A" * 86 + "=="
            for feed in ("latest.yml", "latest-mac.yml"):
                (enterprise / feed).write_text("version: 1.2.3\nsignature: " + sig + "\n")
            (version_dir / "manifest.json").write_text(json.dumps(
                {"manifest": "candidate", "update_metadata_signatures": {"win": sig, "mac": sig}}
            ))
            tools = workspace / "bin"
            tools.mkdir()
            transport = tools / "local_transport"
            transport.write_text(LOCAL_TRANSPORT)
            transport.chmod(0o755)
            for tool in ("ssh", "ssh-keyscan", "scp", "rsync", "gh", "curl"):
                (tools / tool).symlink_to(transport)

            step = publish_step("Publish to the server")["run"]
            step = step.replace("/var/www/", f"{server}/").replace(
                "/run/lock/xcmax-publication.lock", str(workspace / "publication.lock")
            )
            env = dict(
                os.environ,
                PATH=f"{tools}:{os.environ['PATH']}",
                HOME=folder,
                HOST="local-test",
                GITHUB_RUN_ID="400",
                GITHUB_WORKSPACE=folder,
                RUNNER_TEMP=folder,
                GITHUB_REPOSITORY="xcagi/XCagi",
                VERSION="1.2.3.4",
                SERVER_SSH_KEY="local-test",
                TEST_SERVER=str(server),
                FIRST_SITE=str(sites[0]),
                SITE_ROOT=",".join(map(str, sites)),
            )

            runner_temp = workspace / "runner temp"
            runner_temp.mkdir()
            env["RUNNER_TEMP"] = str(runner_temp)
            existing_key = workspace / ".ssh/id_ci"
            existing_key.parent.mkdir()
            existing_key.write_bytes(b"pre-existing relay identity")

            previous_pointer = workspace / "previous-stable-download-release.json"
            stable = server / "update/releases/stable"
            previous_pointer.write_bytes(originals[stable / "download-release.json"])
            pointer_seen = server / "stable-pointer-seen-at-readback"

            def publish(
                attempt, *, fail_readback=False, stop=False, corrupt_upload="",
                fail_feed=False, stale_stable_pointer=False,
            ):
                return subprocess.run(
                    ["bash", "-c", step],
                    cwd=workspace,
                    capture_output=True,
                    text=True,
                    timeout=20,
                    env=dict(
                        env, GITHUB_RUN_ATTEMPT=str(attempt), FAIL_READBACK=str(int(fail_readback)),
                        STOP_PUBLISH=str(int(stop)), CORRUPT_UPLOAD=corrupt_upload,
                        FAIL_FEED=str(int(fail_feed)),
                        STALE_STABLE_POINTER=str(previous_pointer) if stale_stable_pointer else "",
                    ),
                )

            def check_credential_cleanup():
                self.assertEqual(list(runner_temp.iterdir()), [])
                self.assertEqual(existing_key.read_bytes(), b"pre-existing relay identity")

            self.assertEqual(publish(9, stop=True).returncode, 143)
            check_credential_cleanup()
            for attempt, failure in enumerate(("wrong", "short", "missing", "extra"), 10):
                result = publish(attempt, corrupt_upload=failure)
                self.assertNotEqual(result.returncode, 0, result.stderr)
                self.assertIn(
                    "installer checksum mismatch" if failure in ("wrong", "short")
                    else "installer directory differs from checksum list",
                    result.stderr,
                )
                check_credential_cleanup()
                self.assertEqual({p: p.read_bytes() for p in targets}, originals)
                self.assertFalse((official / "enterprise/installer.zip").exists())
                self.assertTrue(os.path.samestat(existing_stat, existing.stat()))
                self.assertEqual(existing.read_bytes(), b"already published")
            extra = official / "enterprise/unexpected.zip"
            extra.write_bytes(b"preserve unrelated original")
            result = publish(19)
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertIn("public installer directory differs from checksum list", result.stderr)
            self.assertEqual(extra.read_bytes(), b"preserve unrelated original")
            self.assertEqual({p: p.read_bytes() for p in targets}, originals)
            self.assertFalse((official / "enterprise/installer.zip").exists())
            check_credential_cleanup()
            extra.unlink()
            result = publish(20, fail_feed=True)
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertEqual({p: p.read_bytes() for p in targets}, originals)
            self.assertFalse((official / "enterprise/latest.yml").exists())
            check_credential_cleanup()
            result = publish(1, fail_readback=True)
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (server / "manifest-seen-at-readback").read_bytes(),
                (version_dir / "manifest.json").read_bytes(),
            )
            self.assertEqual({p: p.read_bytes() for p in targets}, originals)
            self.assertFalse((official / "enterprise/installer.zip").exists())
            check_credential_cleanup()

            # First publish only the installers. All four older stable pointers
            # must retain their original bytes while both websites advance.
            feeds = {path: path.read_bytes() for path in enterprise.glob("latest*.yml")}
            for path in feeds:
                path.unlink()
            manifest = version_dir / "manifest.json"
            pointer = stage / "download-release.json"
            signed_manifest, signed_pointer = manifest.read_bytes(), pointer.read_bytes()
            manifest.write_bytes(b'{"channels":{"official_download":{}}}')
            pointer.write_bytes(b'{"release":"website-only"}')
            result = publish(21, stale_stable_pointer=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(pointer_seen.exists())
            for target in targets:
                expected = originals[target] if target.is_relative_to(stable) else (
                    manifest.read_bytes() if target.name == "manifest.json" else pointer.read_bytes()
                )
                self.assertEqual(target.read_bytes(), expected)
            installer = official / "enterprise/installer.zip"
            published_installer = installer.stat()
            self.assertEqual(installer.read_bytes(), b"accepted bytes")
            check_credential_cleanup()

            # With the original signed feeds available, promote the same installer.
            for path, data in feeds.items():
                path.write_bytes(data)
            manifest.write_bytes(signed_manifest)
            pointer.write_bytes(signed_pointer)
            website_only = {path: path.read_bytes() for path in targets}
            result = publish(22, stale_stable_pointer=True)
            self.assertNotEqual(result.returncode, 0, result.stderr)
            self.assertEqual(pointer_seen.read_bytes(), signed_pointer)
            self.assertEqual({path: path.read_bytes() for path in targets}, website_only)
            self.assertTrue(os.path.samestat(published_installer, installer.stat()))
            self.assertFalse((official / "enterprise/latest.yml").exists())
            self.assertFalse((official / "enterprise/latest-mac.yml").exists())
            check_credential_cleanup()

            result = publish(2)
            self.assertEqual(result.returncode, 0, result.stderr)
            check_credential_cleanup()
            self.assertTrue(os.path.samestat(existing_stat, existing.stat()))
            self.assertEqual(existing.read_bytes(), b"already published")
            self.assertEqual(existing.stat().st_mode & 0o777, 0o644)
            self.assertTrue(os.path.samestat(published_installer, installer.stat()))
            self.assertEqual(installer.read_bytes(), b"accepted bytes")
            self.assertEqual(installer.stat().st_mode & 0o444, 0o444)
            for target in targets:
                source = (enterprise if target.suffix == ".yml" else
                          version_dir if target.name == "manifest.json" else stage)
                self.assertEqual(target.read_bytes(), (source / target.name).read_bytes())

            stable_bytes = {p: p.read_bytes() for p in targets}
            (enterprise / existing.name).write_bytes(b"conflicting replacement")
            (stage / "download-release.json").write_bytes(b'{"release":"different"}\n')
            result = publish(3)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("existing public installer differs", result.stderr)
            check_credential_cleanup()
            self.assertTrue(os.path.samestat(existing_stat, existing.stat()))
            self.assertEqual(existing.read_bytes(), b"already published")
            self.assertEqual({p: p.read_bytes() for p in targets}, stable_bytes)


class TestRelayWorkspaceCleanup(unittest.TestCase):
    def cleanup(self, workspace, *, cwd):
        step = publish_step("Clean relay workspace")
        self.assertEqual(step["if"], "always()")
        script = step["run"]
        return subprocess.run(
            ["bash", "-c", script],
            cwd=cwd,
            capture_output=True,
            text=True,
            env=dict(os.environ, GITHUB_WORKSPACE=str(workspace)),
            timeout=10,
        )

    def test_removes_only_local_staging_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            workspace = root / "relay 工作区"
            workspace.mkdir()
            outside = root / "outside"
            outside.mkdir()
            (outside / "keep.txt").write_text("external")
            (workspace / "keep.txt").write_text("source")
            (workspace / "artifacts").mkdir()
            (workspace / "artifacts/candidate.zip").write_bytes(b"candidate")
            (workspace / "stage").symlink_to(outside, target_is_directory=True)
            for _ in range(2):
                result = self.cleanup(workspace, cwd=root)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse((workspace / "artifacts").exists())
                self.assertFalse((workspace / "stage").is_symlink())
                self.assertEqual((workspace / "keep.txt").read_text(), "source")
                self.assertEqual((outside / "keep.txt").read_text(), "external")

    def test_missing_workspace_never_cleans_current_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "artifacts").mkdir()
            (root / "artifacts/keep.txt").write_text("unchanged")
            for workspace in ("", root / "missing"):
                result = self.cleanup(workspace, cwd=root)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((root / "artifacts/keep.txt").read_text(), "unchanged")


if __name__ == "__main__":
    unittest.main()
