import hashlib
import os

import pytest

from modstore_server import catalog_archive_integrity as integrity


@pytest.fixture(autouse=True)
def clean_cache():
    integrity._browse_sha256.cache_clear()
    yield
    integrity._browse_sha256.cache_clear()


def test_browse_reuses_digest_but_default_rechecks(tmp_path, monkeypatch):
    archive = tmp_path / "item.zip"
    archive.write_bytes(b"catalog bytes")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    original = integrity.sha256_file
    calls = []

    def counted(path):
        calls.append(path)
        return original(path)

    monkeypatch.setattr(integrity, "sha256_file", counted)
    for _ in range(5):
        assert (
            integrity.archive_path(archive.name, digest, (tmp_path,), reuse_browse_digest=True)
            == archive
        )
    assert len(calls) == 1
    assert (
        integrity.archive_path(archive.name, "0" * 64, (tmp_path,), reuse_browse_digest=True)
        is None
    )
    assert len(calls) == 1
    for _ in range(2):
        assert integrity.archive_path(archive.name, digest, (tmp_path,)) == archive
    assert len(calls) == 3


def test_browse_rechecks_replacement_and_rejects_symlink(tmp_path):
    archive = tmp_path / "item.zip"
    archive.write_bytes(b"original")
    digest = hashlib.sha256(b"original").hexdigest()
    old = archive.stat()
    assert (
        integrity.archive_path(archive.name, digest, (tmp_path,), reuse_browse_digest=True)
        == archive
    )
    replacement = tmp_path / "replacement.zip"
    replacement.write_bytes(b"modified")
    os.utime(replacement, ns=(old.st_atime_ns, old.st_mtime_ns))
    replacement.replace(archive)
    assert (
        integrity.archive_path(archive.name, digest, (tmp_path,), reuse_browse_digest=True) is None
    )
    archive.unlink()
    assert (
        integrity.archive_path(archive.name, digest, (tmp_path,), reuse_browse_digest=True) is None
    )
    target = tmp_path / "target.zip"
    target.write_bytes(b"original")
    archive.symlink_to(target)
    assert (
        integrity.archive_path(archive.name, digest, (tmp_path,), reuse_browse_digest=True) is None
    )


def test_changed_during_hash_is_not_cached(tmp_path, monkeypatch):
    archive = tmp_path / "item.zip"
    archive.write_bytes(b"original")
    digest = hashlib.sha256(b"original").hexdigest()
    original = integrity.sha256_file

    def changed(path):
        before = path.stat()
        computed = original(path)
        path.write_bytes(b"modified")
        # Make the equal-size mutation observable on coarse timestamp filesystems.
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1_000_000_000))
        return computed

    monkeypatch.setattr(integrity, "sha256_file", changed)
    assert (
        integrity.archive_path(archive.name, digest, (tmp_path,), reuse_browse_digest=True) is None
    )
    assert integrity._browse_sha256.cache_info().currsize == 0
    monkeypatch.setattr(integrity, "sha256_file", original)
    assert (
        integrity.archive_path(
            archive.name,
            hashlib.sha256(b"modified").hexdigest(),
            (tmp_path,),
            reuse_browse_digest=True,
        )
        == archive
    )
