"""Exercise the scoped component workflow publisher through its CLI."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPT = Path("xc/scripts/dev/publish_ci_workflows_to_root.py")
SOURCE_ROOT = Path("成都修茈科技有限公司/MODstore_deploy/.github/workflows")
WORKFLOWS = {
    "ci-backend-python.yml": "modstore-ci-backend-python.yml",
    "prod-deploy.yml": "modstore-prod-deploy.yml",
    "prod-deploy-receipt.yml": "modstore-prod-deploy-receipt.yml",
}
XC_SOURCE_ROOT = Path("xc/.github/workflows")
XC_WORKFLOWS = {
    "capability-trainer.yml": "fhd-capability-trainer.yml",
    "security-full-scan.yml": "fhd-security-full-scan.yml",
    "ci-cd.yml": "fhd-ci-cd.yml",
}


def test_cli_publishes_current_sources_and_detects_projection_drift(tmp_path: Path) -> None:
    script = tmp_path / SCRIPT
    script.parent.mkdir(parents=True)
    shutil.copyfile(REPO_ROOT / SCRIPT, script)
    sources = tmp_path / SOURCE_ROOT
    sources.mkdir(parents=True)
    for name in WORKFLOWS:
        shutil.copyfile(REPO_ROOT / SOURCE_ROOT / name, sources / name)
    (sources / "build-desktop.yml").write_text("name: historical\njobs: {}\n")
    xc_sources = tmp_path / XC_SOURCE_ROOT
    xc_sources.mkdir(parents=True)
    for name in XC_WORKFLOWS:
        shutil.copyfile(REPO_ROOT / XC_SOURCE_ROOT / name, xc_sources / name)
    (xc_sources / "unregistered.yml").write_text("name: historical\njobs: {}\n")

    output = tmp_path / ".github/workflows"
    output.mkdir(parents=True)
    corporate = output / "corp-site-deploy.yml"
    corporate.write_bytes(b"name: existing corporate deployment\njobs: {}\n")
    retained = corporate.read_bytes()

    def publish(mode: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-I", "-S", str(script), mode],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )

    assert publish("--check").returncode == 1
    generated = publish("--apply")
    assert generated.returncode == 0, generated.stderr
    assert {path.name for path in output.iterdir()} == {
        *WORKFLOWS.values(),
        *XC_WORKFLOWS.values(),
        "corp-site-deploy.yml",
    }
    assert corporate.read_bytes() == retained
    for name in (*WORKFLOWS.values(), *XC_WORKFLOWS.values()):
        assert (output / name).read_bytes() == (REPO_ROOT / ".github/workflows" / name).read_bytes()
    initial = {path.name: path.read_bytes() for path in output.iterdir()}
    assert publish("--check").returncode == 0
    assert publish("--apply").returncode == 0
    assert {path.name: path.read_bytes() for path in output.iterdir()} == initial

    trainer = output / XC_WORKFLOWS["capability-trainer.yml"]
    trainer.write_bytes(trainer.read_bytes() + b"# trainer projection drift\n")
    assert publish("--check").returncode == 1
    assert trainer.read_bytes().endswith(b"# trainer projection drift\n")
    assert publish("--apply").returncode == 0
    assert {path.name: path.read_bytes() for path in output.iterdir()} == initial

    backend = output / WORKFLOWS["ci-backend-python.yml"]
    backend.write_bytes(backend.read_bytes() + b"# projection drift\n")
    assert publish("--check").returncode == 1
    assert backend.read_bytes().endswith(b"# projection drift\n")
    assert publish("--apply").returncode == 0
    assert {path.name: path.read_bytes() for path in output.iterdir()} == initial
