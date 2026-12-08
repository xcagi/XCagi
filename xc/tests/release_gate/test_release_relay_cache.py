"""Run the publisher's artifact fetch step against local ZIP ranges."""

import hashlib
import json
import os
import re
import subprocess
import textwrap
import zipfile
from pathlib import Path

import pytest

WORKFLOW = Path(__file__).resolve().parents[3] / ".github/workflows/publish-release.yml"


@pytest.mark.parametrize("state", ["cold", "shadowed", "hit", "corrupt", "bad-download"])
def test_artifact_fetch_uses_verified_per_user_cache(tmp_path, state):
    source = tmp_path / "archive.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr("installer.txt", "test artifact")
    content = source.read_bytes()
    digest = "sha256:" + hashlib.sha256(content).hexdigest()
    step = WORKFLOW.read_text().split("      - name: Download accepted artifacts in parallel\n", 1)[
        1
    ]
    script = textwrap.dedent(step.split("        run: |\n", 1)[1].split("\n      - ", 1)[0])
    ids = {}

    def artifact_id(match):
        return str(ids.setdefault(match.group(1), len(ids) + 101))

    script = re.sub(r"\$\{\{ steps\.identity\.outputs\.(\w+) \}\}", artifact_id, script)
    target = ids["windows"]
    (tmp_path / "build-artifacts.json").write_text(
        json.dumps(
            [{"id": key, "size_in_bytes": len(content), "digest": digest} for key in ids.values()]
        )
    )
    home = tmp_path / "runner home"
    cache = home / ".xcagi-relay-cache"
    cache.mkdir(parents=True)
    for key in ids.values():
        if key != target or state == "hit":
            (cache / f"{key}.zip").write_bytes(content)
    if state == "corrupt":
        (cache / f"{target}.zip").write_bytes(b"invalid old cache")
    if state == "bad-download":
        source.write_bytes(bytes(len(content)))
    stale = cache / "19.zip"
    stale.write_bytes(b"stale")
    outer = tmp_path / "unrelated cache"
    outer.mkdir()
    unrelated = outer / f"{target}.zip"
    unrelated.write_bytes(b"unrelated cached data")

    tools = tmp_path / "tools"
    tools.mkdir()
    curl = tools / "curl"
    curl.write_text("#!/bin/sh\nexit 1\n")  # No forward proxy or external network in this test.
    curl.chmod(0o755)
    tar = tools / "tar"
    # macOS tar accepts ZIP. Use the same ZIP extraction on GNU tar hosts.
    tar.write_text('#!/bin/sh\nexec python3 -m zipfile -e "$2" "$4"\n')
    tar.chmod(0o755)
    helper = tmp_path / "xc/scripts/package/download_release_range.py"
    helper.parent.mkdir(parents=True)
    helper.write_text(
        textwrap.dedent("""\
        import os, sys
        from pathlib import Path
        start, end, index = map(int, sys.argv[1:])
        part = Path(os.environ["RANGE_PARTS"]) / f"part{index:04d}"
        part.write_bytes(Path("archive.zip").read_bytes()[start:end + 1])
        with open("requests", "a") as log:
            print(os.environ["RANGE_URL"].split("/")[-2], file=log)
    """)
    )
    env = {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "HOME": str(home),
        "GITHUB_API_URL": "https://example.invalid",
        "GITHUB_REPOSITORY": "local/test",
        "GH_TOKEN": "unused",
        "RUNNER_TEMP": str(tmp_path),
    }
    if state == "shadowed":
        env["cache_dir"] = str(outer)
    result = subprocess.run(
        ["bash", "-c", script], cwd=tmp_path, env=env, capture_output=True, text=True
    )
    requests = tmp_path / "requests"
    requested = requests.read_text().splitlines() if requests.exists() else []
    assert requested == ([] if state == "hit" else [str(target)]), result.stderr
    assert unrelated.read_bytes() == b"unrelated cached data"
    accepted = cache / f"{target}.zip"
    installed = tmp_path / "artifacts/windows/installer.txt"
    if state == "bad-download":
        assert result.returncode != 0
        assert "does not match" in result.stdout
        assert not accepted.exists() and not installed.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert accepted.read_bytes() == content
        assert installed.read_text() == "test artifact"
        assert not stale.exists()
