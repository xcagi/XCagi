"""Stage only locked public Cargo artifacts for the existing offline sandbox."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path

import tomllib

_PUBLIC = "registry+https://github.com/rust-lang/crates.io-index"


def _copy(root: Path, target: Path, relative: Path, checksum: str | None = None) -> None:
    source = root / relative
    if source.resolve() != source or not source.is_file():
        return  # --frozen will diagnose an unavailable required dependency.
    dest = target / relative
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, dest)
    if checksum:
        with dest.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != checksum:
                raise ValueError("离线 Cargo 包与锁文件校验和不一致")


def _locked_registry(cwd: Path, target: Path) -> None:
    for directory in (cwd, *cwd.parents):
        lock = directory / "Cargo.lock"
        if lock.is_symlink():
            raise ValueError("Cargo.lock 必须是工作树内的普通文件")
        if lock.is_file():
            break
        if (directory / ".git").exists():
            return
    else:
        return
    with lock.open("rb") as stream:
        packages = tomllib.load(stream).get("package", [])
    registry = Path(os.environ.get("CARGO_HOME") or Path.home() / ".cargo") / "registry"
    if not registry.is_absolute() or registry.resolve() != registry:
        return
    for index in (registry / "index").glob("index.crates.io-*"):
        if not re.fullmatch("index[.]crates[.]io-[a-f0-9]+", index.name):
            continue
        prefix = Path("index") / index.name
        _copy(registry, target, prefix / "config.json")
        for package in packages:
            if not isinstance(package, dict) or package.get("source") != _PUBLIC:
                continue
            name, version, checksum = (
                str(package.get(k, "")) for k in ("name", "version", "checksum")
            )
            if not (
                re.fullmatch(r"[a-zA-Z0-9_-]+", name)
                and re.fullmatch(r"[0-9a-zA-Z.+-]+", version)
                and re.fullmatch(r"[a-f0-9]{64}", checksum)
            ):
                continue
            key = name.lower()
            shard = (
                str(len(key))
                if len(key) < 3
                else "3/" + key[0]
                if len(key) == 3
                else key[:2] + "/" + key[2:4]
            )
            _copy(registry, target, prefix / ".cache" / shard / key)
            _copy(
                registry, target, Path("cache") / index.name / f"{name}-{version}.crate", checksum
            )


def cargo_environment(cwd: Path, scratch: str, config: str, env: dict[str, str]) -> None:
    home = Path(scratch) / "cargo"
    _locked_registry(cwd, home / "registry")
    # A rustup shim cannot resolve the installed compiler under an empty HOME.
    # Resolve the host toolchain outside the project, never forward its user config.
    cargo, rustup = shutil.which("cargo"), shutil.which("rustup")
    if cargo and rustup and os.path.samefile(cargo, rustup):
        binary = subprocess.check_output(
            [rustup, "which", "cargo"], cwd=config, text=True, timeout=10
        ).strip()
        env["PATH"] = str(Path(binary).parent) + os.pathsep + env["PATH"]
    env.update(CARGO_HOME=str(home), CARGO_TARGET_DIR=str(home / "target"), CARGO_INCREMENTAL="0")
