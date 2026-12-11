"""Build a new industry Mod from the actual template and developer entry points."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest

pytestmark = pytest.mark.release_gate
ROOT = Path(__file__).resolve().parents[2]


def test_scaffold_and_package_an_unregistered_industry(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.infrastructure.mods.install_receipts import read_verified_install
    from app.infrastructure.mods.mod_manager import ModManager

    private = Ed25519PrivateKey.generate()
    secret = tmp_path / "test-signing.pem"
    secret.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    pub = tmp_path / "test-public.pem"
    pub.write_bytes(
        private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    monkeypatch.setenv("XCAGI_MOD_PUBLIC_KEY", str(pub))
    script = tmp_path / "scripts/dev/scaffold-industry-mod.sh"
    script.parent.mkdir(parents=True)
    shutil.copy2(ROOT / "scripts/dev" / script.name, script)
    mods = tmp_path / "mods/industry"
    shutil.copytree(ROOT / "mods/industry/coating-industry", mods / "coating-industry")
    template_manifest = mods / "coating-industry" / "manifest.json"
    template_data = json.loads(template_manifest.read_text(encoding="utf-8"))
    template_data["version"] = "9.8.7"
    template_manifest.write_text(json.dumps(template_data, ensure_ascii=False), encoding="utf-8")
    env = dict(
        os.environ, PYTHONPATH=str(ROOT), PATH=f"{Path(sys.executable).parent}:{os.environ['PATH']}"
    )
    args = ["bash", str(script), "示例", "example-industry", '示例 "工坊"']
    subprocess.run(args, env=env, check=True)
    target = mods / "example-industry"
    manifest_path = target / "manifest.json"
    assert validate_industry_manifest(manifest_path, require_baseline=False) == []
    assert any("baseline" in error for error in validate_industry_manifest(manifest_path))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["industry"]["name"] == '示例 "工坊"'
    assert manifest["version"] == "1.0.0"
    assert json.loads(template_manifest.read_text(encoding="utf-8")) == template_data
    assert manifest["onboarding"]["custom_mod_ids"] == []
    assert subprocess.run(args, env=env).returncode != 0
    out = tmp_path / "out"
    subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/build_mod.py"),
            "--src",
            str(target),
            "--out",
            str(out),
            "--sign",
            "--private-key",
            str(secret),
        ],
        env=env,
        check=True,
    )
    with zipfile.ZipFile(out / "example-industry-1.0.0.xcmod") as archive:
        assert json.loads(archive.read("manifest.json")) == manifest
    package = out / "example-industry-1.0.0.xcmod"
    installed = tmp_path / "installed"
    installed.mkdir()
    manager = ModManager(mods_root=str(installed))
    valid, reason, _ = manager.validate_mod_package(str(package))
    assert valid, reason
    ok, reason, _ = manager.install_mod_package(str(package), activate=False)
    assert ok, reason
    assert (
        read_verified_install("example-industry", mods_root=str(installed))["package_version"]
        == "1.0.0"
    )
