import subprocess
import sys
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "scripts/release/public_site_pointer_targets.py"


@pytest.mark.parametrize(
    ("setting", "expected"),
    [
        ("", ["/var/lib/xcmax-public/download-release.json"]),
        (
            "/srv/站点, /srv/site two/,/srv/站点/",
            ["/srv/站点/download-release.json", "/srv/site two/download-release.json"],
        ),
        ("../escape", None),
        ("/", None),
        ("/srv/../etc", None),
        ("/srv/a\n/srv/b", None),
        ("/srv/a'b", None),
        ("/srv/site,", None),
    ],
)
def test_remote_publication_paths(setting, expected):
    run = subprocess.run(
        [sys.executable, SCRIPT],
        env={"XCMAX_PUBLIC_SITE_LIVE_ROOTS": setting},
        capture_output=True,
        text=True,
    )
    if expected is None:
        assert run.returncode != 0 and not run.stdout
    else:
        assert run.returncode == 0, run.stderr
        assert run.stdout.splitlines() == expected
