from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_mod.py"
SPEC = importlib.util.spec_from_file_location("build_mod", SCRIPT)
assert SPEC and SPEC.loader
builder = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(builder)


def test_missing_artifact_defaults_to_mod_and_uses_xcmod(tmp_path: Path) -> None:
    source = tmp_path / "sample-mod"
    source.mkdir()
    (source / "manifest.json").write_text(
        json.dumps({"id": "sample-mod", "name": "Sample", "version": "1.0.0"}),
        encoding="utf-8",
    )
    package, meta = builder.build_xcemp(source, tmp_path / "dist")
    assert package.suffix == ".xcmod"
    assert meta["artifact"] == "mod"


def test_cli_builds_without_host_site_packages(tmp_path: Path) -> None:
    source = tmp_path / "sample-mod"
    source.mkdir()
    (source / "manifest.json").write_text(
        json.dumps({"id": "sample-mod", "name": "Sample", "version": "1.0.0"})
    )
    output = tmp_path / "dist"
    subprocess.run(
        [sys.executable, "-I", "-S", str(SCRIPT), "--src", str(source), "--out", str(output)],
        check=True,
    )
    assert (output / "sample-mod-1.0.0.xcmod").is_file()


def test_employee_pack_uses_xcemp(tmp_path: Path) -> None:
    source = tmp_path / "sample-employee"
    source.mkdir()
    (source / "manifest.json").write_text(
        json.dumps(
            {
                "id": "sample-employee",
                "name": "Sample Employee",
                "version": "1.0.0",
                "artifact": "employee_pack",
            }
        ),
        encoding="utf-8",
    )
    package, meta = builder.build_xcemp(source, tmp_path / "dist")
    assert package.suffix == ".xcemp"
    assert meta["artifact"] == "employee_pack"


def test_package_is_reproducible_across_mtime_and_output_directory(tmp_path: Path) -> None:
    source = tmp_path / "deterministic-employee"
    (source / "nested").mkdir(parents=True)
    (source / "manifest.json").write_text(
        json.dumps(
            {
                "id": "deterministic-employee",
                "name": "Deterministic Employee",
                "version": "1.0.0",
                "artifact": "employee_pack",
            }
        ),
        encoding="utf-8",
    )
    (source / "nested" / "worker.py").write_text("print('ok')\n", encoding="utf-8")

    first_package, first_meta = builder.build_xcemp(source, tmp_path / "first")
    os.utime(source / "manifest.json", (2_000_000_000, 2_000_000_000))
    os.utime(source / "nested" / "worker.py", (2_000_000_001, 2_000_000_001))
    second_package, second_meta = builder.build_xcemp(source, tmp_path / "second")

    assert first_package.read_bytes() == second_package.read_bytes()
    assert first_meta["sha256"] == second_meta["sha256"]
    assert first_meta["files"] == ["manifest.json", "nested/worker.py"]


@pytest.mark.parametrize("directory", ["mods", "mods_admin"])
def test_resolves_employee_package_in_original_or_management_root(tmp_path, monkeypatch, directory):
    pack = tmp_path / directory / "_employees" / "worker"
    pack.mkdir(parents=True)
    (pack / "manifest.json").write_text('{"id":"worker"}')
    monkeypatch.setattr(builder, "REPO_ROOT", tmp_path)
    assert builder._resolve_src("worker", None) == pack
    explicit = tmp_path / "explicit"
    explicit.mkdir()
    assert builder._resolve_src("worker", explicit) == explicit


def test_sign_failure_preserves_existing_release_and_metadata(tmp_path: Path) -> None:
    source = tmp_path / "sample"
    source.mkdir()
    (source / "manifest.json").write_text(
        json.dumps({"id": "sample", "name": "Sample", "version": "1.0"})
    )
    out = tmp_path / "dist"
    package, _ = builder.build_xcemp(source, out)
    metadata = package.with_suffix(".meta.json")
    before = (package.read_bytes(), metadata.read_bytes())
    (source / "data.txt").write_text("different release")
    with pytest.raises((OSError, ValueError)):
        builder.build_xcemp(source, out, sign=True, private_key=tmp_path / "missing.pem")
    assert (package.read_bytes(), metadata.read_bytes()) == before


def test_build_inside_source_excludes_its_own_output(tmp_path: Path) -> None:
    import zipfile

    (tmp_path / "manifest.json").write_text(
        json.dumps({"id": "sample", "name": "Sample", "version": "1.0"})
    )
    out = tmp_path / "build"
    package, _ = builder.build_xcemp(tmp_path, out)
    before = package.read_bytes()
    builder.build_xcemp(tmp_path, out)
    with zipfile.ZipFile(package) as archive:
        assert archive.namelist() == ["manifest.json"]
    assert package.read_bytes() == before


@pytest.mark.parametrize("layer", ["foundation", "system", "industry", "custom"])
def test_sdk_and_builder_resolve_the_same_package_in_each_business_layer(
    tmp_path, monkeypatch, layer
):
    from app.mod_sdk.mod_source_paths import mod_source_dir
    from tests.test_mods.test_mod_ed25519_signing import _gen_keypair, _trust_only, _write_priv_pem

    private, _, public = _gen_keypair()
    _trust_only(monkeypatch, public)
    private_key = Path(_write_priv_pem(private, tmp_path / "key.pem"))
    monkeypatch.setattr(builder, "REPO_ROOT", tmp_path)
    source = tmp_path / "mods" / layer / "example"
    source.mkdir(parents=True)
    (source / "manifest.json").write_text(
        json.dumps({"id": "example", "name": "Example", "version": "1.0.0"})
    )
    (tmp_path / "mods/example/__pycache__").mkdir(parents=True)
    assert mod_source_dir("example", repo_root=tmp_path) == source
    selected = builder._resolve_src("example", None)
    assert selected == source
    package, meta = builder.build_xcemp(selected, tmp_path / "dist", sign=True, private_key=private_key)
    assert meta["sign"] and "META-INF/signature.json" in meta["files"]
    assert package.name == "example-1.0.0.xcmod"
    assert meta["id"] == "example"
