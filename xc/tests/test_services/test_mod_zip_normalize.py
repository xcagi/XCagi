"""Regression for actual nested ZIP normalization without directory loss."""

import zipfile
from pathlib import Path

import pytest

from app.domain.shared_services.mod_zip_normalize import normalize_package_zip_path


def test_nested_zip_preserves_empty_directories_and_file_bytes(tmp_path: Path):
    src = tmp_path / "nested.zip"
    payload = b"0123456789" * 300_000
    with zipfile.ZipFile(src, "w") as archive:
        archive.writestr("sample/", b"")
        archive.writestr("sample/manifest.json", '{"id":"sample"}')
        archive.writestr("sample/runtime/cache/", b"")
        archive.writestr("sample/runtime/data.bin", payload)
    output = Path(normalize_package_zip_path(str(src)))
    try:
        assert output != src
        with zipfile.ZipFile(output) as archive:
            assert archive.testzip() is None
            assert "runtime/cache/" in archive.namelist()
            assert archive.read("runtime/data.bin") == payload
            archive.extractall(tmp_path / "installed")
        assert (tmp_path / "installed/runtime/cache").is_dir()
        assert (tmp_path / "installed/runtime/data.bin").read_bytes() == payload
    finally:
        if output != src:
            output.unlink(missing_ok=True)


def test_nested_zip_does_not_use_whole_member_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    src = tmp_path / "nested.zip"
    with zipfile.ZipFile(src, "w") as archive:
        archive.writestr("sample/manifest.json", '{"id":"sample"}')
        archive.writestr("sample/data.bin", b"x" * 3_000_000)

    def reject_whole_read(*args, **kwargs):
        raise AssertionError("normalizer must stream file members")

    monkeypatch.setattr(zipfile.ZipFile, "read", reject_whole_read)
    output = Path(normalize_package_zip_path(str(src)))
    try:
        with zipfile.ZipFile(output) as archive, archive.open("data.bin") as stream:
            assert sum(len(chunk) for chunk in iter(lambda: stream.read(64 * 1024), b"")) == 3_000_000
    finally:
        if output != src:
            output.unlink(missing_ok=True)


@pytest.mark.parametrize("signed", [False, True])
def test_root_and_signed_packages_are_not_rewritten(tmp_path: Path, signed: bool):
    src = tmp_path / "original.zip"
    with zipfile.ZipFile(src, "w") as archive:
        archive.writestr("sample/manifest.json" if signed else "manifest.json", '{"id":"sample"}')
        if signed:
            archive.writestr("META-INF/signature.json", "{}")
    before = src.read_bytes()
    assert normalize_package_zip_path(str(src)) == str(src)
    assert src.read_bytes() == before
