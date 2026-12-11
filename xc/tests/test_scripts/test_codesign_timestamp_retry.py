"""Exercise the real wrapper without invoking Apple's signing service."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("message", "recover", "expected_attempts", "expected_exit"),
    [
        ("A timestamp was expected but was not found.", True, 2, 0),
        ("timestamp service not available", True, 2, 0),
        ("A timestamp was expected but was not found.", False, 3, 65),
        ("certificate expired", False, 1, 65),
    ],
)
def test_codesign_retries_only_transient_timestamp_failures(
    tmp_path, message, recover, expected_attempts, expected_exit
):
    tool = tmp_path / "codesign-fixture"
    tool.write_text(
        "#!/bin/sh\n"
        'printf "%s\\n" "$*" >> "$COMMANDS"\n'
        'test "$1" = "--timestamp" || exit 99\n'
        'count=$(wc -l < "$COMMANDS")\n'
        'if [ "$RECOVER" = "1" ] && [ "$count" -gt 1 ]; then exit 0; fi\n'
        'echo "$MESSAGE" >&2\nexit 65\n'
    )
    tool.chmod(0o700)
    wrapper = tmp_path / "wrapper"
    source = (ROOT / "scripts/package/codesign-retry-bin/codesign").read_text()
    # Production retains the absolute Apple executable and every signing flag.
    wrapper.write_text(source.replace('/usr/bin/codesign "$@"', f'"{tool}" "$@"'))
    sleep = tmp_path / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o700)
    commands = tmp_path / "commands"
    result = subprocess.run(
        [shutil.which("bash"), str(wrapper), "--timestamp", "--sign", "Synthetic", "Fixture.app"],
        env={
            **os.environ,
            "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
            "COMMANDS": str(commands),
            "MESSAGE": message,
            "RECOVER": str(int(recover)),
            "XCAGI_CODESIGN_MAX_ATTEMPTS": "3",
        },
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == expected_exit, result.stderr
    assert commands.read_text().splitlines() == [
        "--timestamp --sign Synthetic Fixture.app"
    ] * expected_attempts
