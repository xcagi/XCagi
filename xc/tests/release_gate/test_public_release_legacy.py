"""First-use checks for per-pointer archives made by the pre-journal workflow."""

import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def helpers(monkeypatch):
    scripts = Path(__file__).resolve().parents[2] / "scripts/package"
    monkeypatch.syspath_prepend(str(scripts))
    return (
        importlib.import_module("public_release_pointer").pointer_transaction,
        importlib.import_module("public_release_legacy").check_legacy_baseline,
    )


def _legacy(publish, root, attempt, targets, label, count):
    directory = root / attempt
    directory.mkdir(parents=True)
    for name in {target.name for target in targets}:
        (directory / name).write_text(json.dumps({"name": name, "label": label}))
    for i, target in enumerate(targets):
        target.parent.mkdir(parents=True, exist_ok=True)
        publish(target, directory / f"pointer-{i}", snapshot=True)
    for i, target in enumerate(targets[:count]):
        publish(target, directory / f"pointer-{i}", source=directory / target.name)
    return directory


def _targets(tmp, version):
    return [
        tmp / version / "manifest.json",
        tmp / version / "download-release.json",
        tmp / "stable/download-release.json",
        tmp / "site/download-release.json",
    ]


def test_hard_kill_then_failed_new_snapshot_cannot_adopt_split(helpers, tmp_path):
    publish, check = helpers
    root = tmp_path / "promotion"
    _legacy(publish, root, "25-1", _targets(tmp_path, "v1"), "old", 4)
    targets = _targets(tmp_path, "v2")
    first = _legacy(publish, root, "26-1", targets, "new", 1)
    # Another old attempt snapshots this split then normally rolls back.
    retry = _legacy(publish, root, "26-2", targets, "newer", 4)
    for i, target in enumerate(targets):
        publish(target, retry / f"pointer-{i}", restore=True)
    before = [target.read_bytes() if target.exists() else None for target in targets]
    with pytest.raises(ValueError, match="unresolved legacy publication 26-1"):
        check(root)
    assert [target.read_bytes() if target.exists() else None for target in targets] == before

    # Operator has reconciled original bytes; next adoption can proceed.
    for i, target in enumerate(targets):
        publish(target, first / f"pointer-{i}", restore=True)
    check(root)


def test_live_roll_forward_and_prior_versions_are_accepted(helpers, tmp_path):
    publish, check = helpers
    root = tmp_path / "promotion"
    site = tmp_path / "site/download-release.json"
    alias = tmp_path / "other-site"
    alias.symlink_to(site.parent, target_is_directory=True)
    for number in range(1, 5):
        targets = _targets(tmp_path, f"v{number}")
        if number % 2 == 0:
            targets[-1] = alias / site.name
        _legacy(publish, root, f"{number}-1", targets, str(number), len(targets))
    check(root)


def test_complete_archive_with_partial_rollback_is_blocked(helpers, tmp_path):
    publish, check = helpers
    root = tmp_path / "promotion"
    targets = _targets(tmp_path, "v2")
    _legacy(publish, root, "10-1", _targets(tmp_path, "v1"), "old", 4)
    interrupted = _legacy(publish, root, "9-3", targets, "new", 4)
    publish(targets[0], interrupted / "pointer-0", restore=True)
    with pytest.raises(ValueError, match="unresolved legacy publication"):
        check(root)
    for i, target in enumerate(targets):
        publish(target, interrupted / f"pointer-{i}", restore=True)
    check(root)


def test_no_public_writes_need_no_migration_and_bad_evidence_blocks(helpers, tmp_path):
    publish, check = helpers
    root = tmp_path / "promotion"
    interrupted = root / "100-1/pointer-0"
    interrupted.mkdir(parents=True)
    (interrupted / "previous").write_bytes(b"only a snapshot in progress")
    check(root)
    targets = _targets(tmp_path, "v1")
    attempt = _legacy(publish, root, "99-2", targets, "incoming", 4)
    (attempt / "pointer-0/replacement").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="99-2.*replacement"):
        check(root)


def test_foreign_live_bytes_and_retargeted_site_are_not_adopted(helpers, tmp_path):
    publish, check = helpers
    root = tmp_path / "promotion"
    real = tmp_path / "real"
    real.mkdir()
    site = tmp_path / "site"
    site.symlink_to(real, target_is_directory=True)
    targets = _targets(tmp_path, "v1")
    _legacy(publish, root, "1-1", targets, "one", 4)
    old = targets[-1].read_bytes()
    targets[-1].write_text('{"foreign": true}')
    with pytest.raises(ValueError, match="unresolved legacy publication 1-1"):
        check(root)
    another = tmp_path / "another"
    another.mkdir()
    site.unlink()
    site.symlink_to(another, target_is_directory=True)
    targets[-1].write_bytes(old)
    with pytest.raises(ValueError, match="unresolved legacy publication 1-1"):
        check(root)
