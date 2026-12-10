"""Run the real retry shell with isolated node and sleep processes."""

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "mode,expected_calls,success",
    [
        ("503_once", 2, True),
        ("checksum", 1, False),
        ("certificate", 1, False),
        ("timeout", 3, False),
    ],
)
def test_installer_retries_only_transient_failures(tmp_path, mode, expected_calls, success):
    binary = tmp_path / "bin"
    binary.mkdir()
    counter = tmp_path / "calls"
    node = binary / "node"
    node.write_text(
        f"#!{sys.executable}\n"
        + """
import os,sys
from pathlib import Path
p=Path(os.environ["TEST_CALLS"])
count=int(p.read_text())+1 if p.exists() else 1
p.write_text(str(count))
assert sys.argv[1:]==["node_modules/electron/install.js"]
mode=os.environ["TEST_MODE"]
if mode=="503_once" and count>1: sys.exit(0)
print({"503_once":"HTTPError: Response code 503 (Service Unavailable)",
       "checksum":"Error: SHA256 checksum mismatch", "certificate":"Error: CERT_HAS_EXPIRED",
       "timeout":"Error: ETIMEDOUT"}[mode])
sys.exit(7)
"""
    )
    node.chmod(0o755)
    sleep = binary / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o755)
    script = Path(__file__).resolve().parents[2] / "scripts/package/install-electron-with-retry.sh"
    env = {
        **os.environ,
        "PATH": str(binary) + os.pathsep + os.environ["PATH"],
        "TEST_CALLS": str(counter),
        "TEST_MODE": mode,
    }
    result = subprocess.run(
        ["bash", str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10
    )
    assert (result.returncode == 0) is success
    assert result.returncode == (0 if success else 7)
    assert int(counter.read_text()) == expected_calls
