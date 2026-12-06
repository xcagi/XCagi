import os
from pathlib import Path
import subprocess
import sys

import pytest


DEV = Path(__file__).resolve().parents[2] / "scripts/dev"


@pytest.mark.parametrize(
    "entry",
    [
        "mod_pilot_setup_alipay_keys.sh",
        "run_mod_pilot_local.sh",
        "capture_mod_pilot_evidence.sh",
        "bootstrap_modstore_daily_local.sh",
        "mod_pilot_verify_alipay.py",
        "mod_pilot_setup_merchant.py",
    ],
)
def test_pilot_entry_requires_its_external_installation(tmp_path, entry):
    # Provision the old archive with a writable distribution to catch implicit reuse.
    old = (
        tmp_path
        / "XCMAX-archives"
        / "m0-fhd-bulk-20260605"
        / "成都修茈科技有限公司"
        / "MODstore_deploy"
    )
    (old / "modstore_server").mkdir(parents=True)
    run = subprocess.run(
        ["bash" if entry.endswith(".sh") else sys.executable, DEV / entry],
        env={"HOME": str(tmp_path), "PATH": os.defpath},
        capture_output=True,
        text=True,
    )
    assert run.returncode != 0
    assert "MODSTORE_DEPLOY_ROOT" in run.stderr
    assert list(old.iterdir()) == [old / "modstore_server"]


def test_bootstrap_uses_supplied_distribution_and_child_failure(tmp_path):
    scripts = tmp_path / "installed distribution/scripts"
    scripts.mkdir(parents=True)
    helper = scripts / "pull_prod_env_for_local.sh"
    helper.write_text('printf "%s" "$MODSTORE_DEPLOY_ROOT" > "$HOME/called"\nexit 17\n')
    run = subprocess.run(
        ["bash", DEV / "bootstrap_modstore_daily_local.sh"],
        env={"HOME": str(tmp_path), "PATH": os.defpath, "MODSTORE_DEPLOY_ROOT": str(scripts.parent)},
        capture_output=True,
    )
    assert run.returncode == 17
    assert (tmp_path / "called").read_text() == str(scripts.parent)
