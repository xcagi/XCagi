"""Full original DMG script: narrow EBUSY retry and a real local macOS image."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).resolve().parents[2] / "scripts/package/create-mac-dmg.sh"
pytestmark = pytest.mark.skipif(os.name != "posix", reason="macOS packaging Bash CLI contract")


def executable(path: Path, body: str):
    path.write_text(body)
    path.chmod(0o755)


def run_case(tmp_path: Path, mode: str, *, native=False):
    root = tmp_path / "repo"
    script = root / "scripts/package/create-mac-dmg.sh"
    script.parent.mkdir(parents=True)
    script.write_bytes(SOURCE.read_bytes())
    tools = tmp_path / "tool-bin"
    tools.mkdir()
    temp = tmp_path / "temporary"
    temp.mkdir()
    app = tmp_path / "Fixture.app"
    (app / "Contents").mkdir(parents=True)
    payload = app / "Contents/payload.txt"
    payload.write_text("Synthetic DMG retry acceptance.\n")
    before = payload.read_bytes()
    trace = tmp_path / "trace.jsonl"
    image = tmp_path / "candidate.dmg"
    executable(
        tools / "hdiutil",
        f"#!{sys.executable}\n"
        + """import json,os,sys
from pathlib import Path
trace=Path(os.environ['DMG_TRACE']);mode=os.environ['DMG_MODE'];native=os.environ['DMG_NATIVE']=='1'
previous=[json.loads(line) for line in trace.read_text().splitlines()] if trace.exists() else []
with trace.open('a') as f:f.write(json.dumps(sys.argv[1:])+'\\n')
if sys.argv[1]=='create':
 count=1+sum(row[0]=='create' for row in previous)
 path=Path(sys.argv[-1])
 if count>1 and path.exists():raise SystemExit('partial image was retained before retry')
 busy=mode=='exhausted' or (mode in ('transient','busy_then_permanent') and count==1)
 if busy:
  path.write_bytes(b'partial image');print('hdiutil: create failed - Resource busy',file=sys.stderr);sys.exit(16)
 if mode in ('permanent','busy_then_permanent'):
  print('hdiutil: create failed - Operation not permitted',file=sys.stderr);sys.exit(37)
 if mode=='silent_busy':sys.exit(16)
 if native:os.execv('/usr/bin/hdiutil',['/usr/bin/hdiutil',*sys.argv[1:]])
 path.write_bytes(b'unit image');sys.exit(0)
if native:os.execv('/usr/bin/hdiutil',['/usr/bin/hdiutil',*sys.argv[1:]])
assert sys.argv[1]=='verify' and Path(sys.argv[-1]).read_bytes()==b'unit image'
""",
    )
    executable(
        tools / "sleep",
        f"#!{sys.executable}\n"
        + """import json,os,subprocess,sys
from pathlib import Path
p=Path(os.environ['DMG_SLEEPS']);rows=json.loads(p.read_text()) if p.exists() else [];rows.append(int(sys.argv[1]));p.write_text(json.dumps(rows))
if os.environ['DMG_NATIVE']=='1':subprocess.run(['/bin/sleep',sys.argv[1]],check=True)
""",
    )
    executable(tools / "security", "#!/bin/sh\nexit 0\n")
    executable(
        tools / "xcrun",
        f"#!{sys.executable}\n"
        + """from pathlib import Path
import os
Path(os.environ['DMG_NOTARY_CALLED']).write_text('unexpected notarization')
raise SystemExit(98)
""",
    )
    if not native:
        executable(tools / "uname", '#!/bin/sh\nprintf "Darwin\\n"\n')
        executable(tools / "xattr", "#!/bin/sh\nexit 0\n")
        executable(
            tools / "ditto",
            f"#!{sys.executable}\n"
            + """import shutil,sys
shutil.copytree(sys.argv[-2],sys.argv[-1])
""",
        )
    env = {
        "PATH": str(tools) + ":/usr/bin:/bin:/usr/sbin:/sbin",
        "TMPDIR": str(temp),
        "DMG_MODE": mode,
        "DMG_NATIVE": "1" if native else "0",
        "DMG_TRACE": str(trace),
        "DMG_SLEEPS": str(tmp_path / "sleeps.json"),
        "DMG_NOTARY_CALLED": str(tmp_path / "notary-called"),
    }
    result = subprocess.run(
        ["/bin/bash", str(script), str(app), str(image), "XCAGIRetryAcceptance"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    calls = [json.loads(line) for line in trace.read_text().splitlines()]
    sleeps = (
        json.loads((tmp_path / "sleeps.json").read_text())
        if (tmp_path / "sleeps.json").exists()
        else []
    )
    assert payload.read_bytes() == before
    assert not (tmp_path / "notary-called").exists()
    assert list(temp.iterdir()) == []
    return result, calls, sleeps, image, before


@pytest.mark.parametrize(
    "mode,code,attempts,sleeps",
    [
        ("healthy", 0, 1, []),
        ("transient", 0, 2, [2]),
        ("permanent", 37, 1, []),
        ("busy_then_permanent", 37, 2, [2]),
        ("exhausted", 16, 3, [2, 4]),
        ("silent_busy", 16, 1, []),
    ],
)
def test_full_dmg_script_retries_only_the_current_known_busy_error(
    tmp_path, mode, code, attempts, sleeps
):
    result, calls, actual_sleeps, _, _ = run_case(tmp_path, mode)
    assert result.returncode == code, result.stderr
    creates = [row for row in calls if row[0] == "create"]
    assert len(creates) == attempts
    assert all(row == creates[0] for row in creates)
    assert actual_sleeps == sleeps
    assert sum(row[0] == "verify" for row in calls) == int(code == 0)


@pytest.mark.skipif(sys.platform != "darwin", reason="Native macOS disk-image contract")
def test_native_hdiutil_creates_verifies_and_mounts_same_source_after_busy(tmp_path):
    result, calls, sleeps, image, expected = run_case(tmp_path, "transient", native=True)
    assert result.returncode == 0, result.stderr
    assert len([row for row in calls if row[0] == "create"]) == 2 and sleeps == [2]
    mount = tmp_path / "readonly-mount"
    mount.mkdir()
    subprocess.run(
        [
            "/usr/bin/hdiutil",
            "attach",
            "-readonly",
            "-nobrowse",
            "-mountpoint",
            str(mount),
            str(image),
        ],
        capture_output=True,
        check=True,
    )
    try:
        assert (mount / "Fixture.app/Contents/payload.txt").read_bytes() == expected
        assert (mount / "Applications").is_symlink()
    finally:
        subprocess.run(["/usr/bin/hdiutil", "detach", str(mount)], capture_output=True, check=True)
    if os.environ.get("XCAGI_DMG_RETRY_EVIDENCE"):
        report = Path(os.environ["XCAGI_DMG_RETRY_EVIDENCE"])
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            json.dumps(
                {
                    "source_script_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
                    "source_sha": subprocess.check_output(
                        ["git", "rev-parse", "HEAD"], cwd=SOURCE.parent, text=True
                    ).strip(),
                    "injected_busy_failures": 1,
                    "create_attempts": 2,
                    "cooldown_seconds": sleeps,
                    "real_hdiutil_create_verify_and_readonly_mount": True,
                    "source_app_bytes_preserved": True,
                    "temporary_source_and_error_files_removed": True,
                    "notary_submissions": 0,
                    "image_sha256": hashlib.sha256(image.read_bytes()).hexdigest(),
                    "scope": "Synthetic unsigned image only; not release signing/notarization or customer app acceptance.",
                },
                indent=2,
            )
        )
