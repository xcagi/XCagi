"""Verify the media consumed by desktop and Harmony builds and historical receipt readers."""

import hashlib
import json
import runpy
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

PRODUCT = Path(__file__).resolve().parents[2]
MATERIALIZER = Path("scripts/dev/materialize_media_assets.mjs")
REGISTRY = Path("config/media-aliases.json")


@pytest.fixture
def product_media(tmp_path):
    for relative in (MATERIALIZER, REGISTRY):
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PRODUCT / relative, tmp_path / relative)
    aliases = json.loads((tmp_path / REGISTRY).read_text())["aliases"]
    for entry in aliases.values():
        source = Path(entry["source"])
        (tmp_path / source).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(PRODUCT / source, tmp_path / source)
    return tmp_path, aliases


def materialize(root, *args):
    return subprocess.run(
        ["node", str(root / MATERIALIZER), *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def test_product_media_clean_build_verifies_then_restores_scoped_bytes(product_media):
    root, aliases = product_media
    assert materialize(root, "--check").returncode == 0
    assert all(not (root / target).exists() for target in aliases)
    for scope in ("frontend", "harmony"):
        result = materialize(root, scope)
        assert result.returncode == 0, result.stderr
        restored = [
            (root / target, entry) for target, entry in aliases.items() if entry["scope"] == scope
        ]
        assert restored
        for target, entry in restored:
            data = target.read_bytes()
            assert data == (root / entry["source"]).read_bytes()
            assert (
                len(data) == entry["size"] and hashlib.sha256(data).hexdigest() == entry["sha256"]
            )
        if scope == "frontend":
            assert all(
                not (root / target).exists()
                for target, entry in aliases.items()
                if entry["scope"] == "harmony"
            )
    stale = root / next(iter(aliases))
    stale.write_bytes(b"stale build output")
    assert materialize(root).returncode == 0
    assert (
        hashlib.sha256(stale.read_bytes()).hexdigest()
        == aliases[stale.relative_to(root).as_posix()]["sha256"]
    )


def test_changed_canonical_media_blocks_every_destination(product_media):
    root, aliases = product_media
    source = root / list(aliases.values())[-1]["source"]
    data = source.read_bytes()
    source.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    result = materialize(root)
    assert result.returncode != 0 and "Canonical media checksum mismatch" in result.stderr
    assert all(not (root / target).exists() for target in aliases)


def test_product_media_cannot_write_through_a_link(product_media, tmp_path_factory):
    root, aliases = product_media
    target = root / next(iter(aliases))
    target.parent.mkdir(parents=True, exist_ok=True)
    outside = tmp_path_factory.mktemp("other") / "preserve.png"
    outside.write_bytes(b"existing file")
    target.symlink_to(outside)
    result = materialize(root)
    assert result.returncode != 0 and "symlink" in result.stderr
    assert outside.read_bytes() == b"existing file"


@pytest.mark.parametrize("reader", ["macos", "webadmin"])
def test_historical_receipt_reader_hashes_restored_bytes_and_rejects_missing_evidence(
    tmp_path, monkeypatch, reader
):
    historical = PRODUCT / "docs/evidence/e2e"
    if reader == "macos":
        monkeypatch.setitem(
            sys.modules, "acc_core", SimpleNamespace(REPO=tmp_path, OUT=tmp_path / "round")
        )
        digest = runpy.run_path(
            str(historical / "feature-acceptance-20260929/macos/acc_finalize.py")
        )["sha"]
    else:
        digest = runpy.run_path(
            str(historical / "feature-acceptance-webadmin-20260929/tools/register_evidence.py")
        )["sha256_file"]
        monkeypatch.setitem(digest.__globals__, "REPO_ROOT", tmp_path)
    load_resolver = Mock(side_effect=AssertionError("Historical reader loaded the retired resolver"))
    monkeypatch.setattr(runpy, "run_path", load_resolver)
    original = tmp_path / "sample.png"
    original.write_bytes(b"original test fixture")
    assert digest(original) == hashlib.sha256(b"original test fixture").hexdigest()

    path = tmp_path / "xc/docs/evidence/old" / original.name
    path.parent.mkdir(parents=True)
    with pytest.raises(FileNotFoundError, match="archive manifest") as missing:
        digest(path)
    assert str(path) in str(missing.value)
    assert not path.exists()

    for data in (original.read_bytes(), b"replaced test fixture"):
        path.write_bytes(data)
        assert digest(path) == hashlib.sha256(data).hexdigest()
    load_resolver.assert_not_called()
