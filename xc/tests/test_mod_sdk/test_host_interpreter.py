"""Approval identity and an actual child of a clean native Python venv."""

import asyncio
import json
import os
import shutil
import sys
import venv
from pathlib import Path

import pytest

from app.mod_sdk.employee_tools.host_interpreter import (
    InterpreterIdentityError,
    checked_interpreter,
    interpreter_identity,
)
from app.mod_sdk.employee_tools.processes import CommandRunner


def test_approved_native_venv_starts_with_its_own_prefix(tmp_path):
    environment = tmp_path / "approved env"
    venv.EnvBuilder(with_pip=False).create(environment)
    executable = environment / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    identity = interpreter_identity(str(executable))
    child = (
        "import json,os,sys; "
        "p='/proc/self/exe' if sys.platform.startswith('linux') else sys.executable; "
        "s=os.stat(p); print(json.dumps([sys.executable,sys.prefix,s.st_dev,s.st_ino]))"
    )
    result = asyncio.run(
        CommandRunner(asyncio.create_subprocess_exec, os.environ).run(
            [str(executable), "-c", child], approved_interpreter=identity
        )
    )
    assert result["ok"], result
    actual, prefix, device, inode = json.loads(result["stdout"])
    assert Path(actual).samefile(executable) and Path(prefix).samefile(environment)
    assert (device, inode) == (identity["device"], identity["inode"])
    assert result["host_interpreter"] == identity
    assert identity["launch_binding"] == (
        "linux-fd" if sys.platform.startswith("linux") else "path-recheck"
    )


@pytest.mark.parametrize("change", ["selection", "replacement", "missing", "old"])
def test_verification_blocks_changed_or_missing_approval_before_spawn(tmp_path, change):
    selected = tmp_path / Path(sys.executable).name
    shutil.copy2(sys.executable, selected)
    original = interpreter_identity(str(selected))
    copy = tmp_path / ("alternate-" + selected.name)
    shutil.copy2(sys.executable, copy)
    if change == "selection":
        selected = copy
    elif change == "replacement":
        os.replace(copy, selected)
        assert interpreter_identity(str(selected))["sha256"] == original["sha256"]
    elif change == "missing":
        selected.unlink()
    else:
        original = {}

    async def unexpected_spawn(*args, **kwargs):
        pytest.fail("a failed identity check must not launch a child process")

    with pytest.raises(InterpreterIdentityError):
        asyncio.run(
            CommandRunner(unexpected_spawn, {}).run(
                [str(selected), "--version"], approved_interpreter=original
            )
        )


def test_content_commitment_distinguishes_normal_file_edits_without_starting_them(tmp_path):
    sample = tmp_path / "identity-fixture.txt"
    sample.write_bytes(b"first sample\n")
    sample.chmod(0o700)
    first = interpreter_identity(str(sample))
    sample.write_bytes(b"other sample\n")
    second = interpreter_identity(str(sample))
    assert first["size"] == second["size"] and first["inode"] == second["inode"]
    assert first["sha256"] != second["sha256"]
    with pytest.raises(InterpreterIdentityError, match="differs"):
        with checked_interpreter(str(sample), expected=first):
            pytest.fail("changed contents must not reach the launch boundary")


def test_unsupported_host_cannot_issue_an_interpreter_identity(monkeypatch):
    monkeypatch.setattr(sys, "platform", "unverified-platform")
    with pytest.raises(InterpreterIdentityError, match="unsupported"):
        interpreter_identity(sys.executable)
