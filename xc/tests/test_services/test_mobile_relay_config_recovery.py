from __future__ import annotations

import json
import logging

import pytest


def _private_config_store(tmp_path):
    from app.application.desktop_relay.configuration import ConfigurationPorts, RelayConfigStore

    path = tmp_path / "private.json"
    store: RelayConfigStore
    store = RelayConfigStore(
        ConfigurationPorts(
            path=lambda: path,
            legacy_path=lambda: tmp_path / "legacy.json",
            migration_done=lambda: False,
            mark_migrated=lambda: None,
            read_config=lambda: store.read(),
            write_config=lambda data: store.write(data),
            base_url=lambda: "https://relay.invalid/",
        ),
        logging.getLogger("relay-test-config"),
    )
    return path, store


def test_config_component_missing_primary_does_not_restore_backup(tmp_path):
    path, store = _private_config_store(tmp_path)
    backup = path.with_name(path.name + ".bak")
    backup.write_text(json.dumps({"relay_id": "old", "desktop_token": "old-private"}))

    assert store.read() == {}
    assert not path.exists()
    assert json.loads(backup.read_text()) == {"relay_id": "old", "desktop_token": "old-private"}


def test_config_component_missing_primary_allows_legacy_migration_after_read(tmp_path):
    path, store = _private_config_store(tmp_path)
    backup = path.with_name(path.name + ".bak")
    backup.write_text(json.dumps({"relay_id": "old", "desktop_token": "old-private"}))
    legacy = {"relay_id": "legacy", "desktop_token": "legacy-private"}
    (tmp_path / "legacy.json").write_text(json.dumps(legacy))

    assert store.read() == {}
    store.migrate_legacy_once()

    assert store.read() == legacy
    assert json.loads(path.read_text()) == legacy


@pytest.mark.parametrize("corrupt", ["", "{broken", "[]"])
def test_config_component_recovers_corrupt_primary_from_backup(tmp_path, corrupt):
    path, store = _private_config_store(tmp_path)
    original = {"relay_id": "r", "desktop_token": "private"}
    backup = path.with_name(path.name + ".bak")
    backup.write_text(json.dumps(original))
    path.write_text(corrupt)

    assert store.read() == original
    assert json.loads(path.read_text()) == original
    assert json.loads(backup.read_text()) == original


@pytest.mark.parametrize("corrupt", [b"\xff", b'{"label":"\xe4\xb8', b'{"label":"\x80"}'])
def test_config_component_recovers_invalid_utf8_primary(tmp_path, corrupt):
    from app.application.desktop_relay.protocols import RelayBinding

    path, store = _private_config_store(tmp_path)
    original = {"relay_id": "r", "desktop_token": "synthetic"}
    backup = path.with_name(path.name + ".bak")
    backup.write_text(json.dumps(original), encoding="utf-8")
    path.write_bytes(corrupt)
    assert store.read() == original
    assert json.loads(path.read_text(encoding="utf-8")) == original
    assert json.loads(backup.read_text(encoding="utf-8")) == original
    assert (
        store.update_if_current(
            RelayBinding("other", "synthetic", "https://relay.invalid/"), {"relay_id": "other"}
        )
        is None
    )
    assert store.read() == original


@pytest.mark.parametrize("primary", [b"{broken", b"\xff"])
def test_config_component_invalid_utf8_backup_is_unreadable(tmp_path, primary):
    path, store = _private_config_store(tmp_path)
    backup = path.with_name(path.name + ".bak")
    backup.write_bytes(b"\xff")
    path.write_bytes(primary)
    assert store.read() == {}
    assert path.read_bytes() == primary
    assert backup.read_bytes() == b"\xff"


@pytest.mark.parametrize("primary_exists", [False, True])
def test_config_component_invalid_utf8_backup_does_not_override_primary(tmp_path, primary_exists):
    path, store = _private_config_store(tmp_path)
    backup = path.with_name(path.name + ".bak")
    backup.write_bytes(b"\xff")
    original = {"relay_id": "r", "desktop_token": "synthetic"}
    if primary_exists:
        path.write_text(json.dumps(original), encoding="utf-8")
    assert store.read() == (original if primary_exists else {})
    assert path.exists() == primary_exists
    assert backup.read_bytes() == b"\xff"


def test_config_component_recovers_from_backup_when_primary_is_empty(tmp_path):
    path, store = _private_config_store(tmp_path)
    original = {"relay_id": "r", "desktop_token": "private"}
    store.write(original)
    store.write({**original, "pairing_code": "123456"})
    path.write_text("", encoding="utf-8")

    assert store.read() == original
    assert json.loads(path.read_text(encoding="utf-8")) == original
    backup = path.with_name(path.name + ".bak")
    assert json.loads(backup.read_text(encoding="utf-8")) == original


def test_config_component_corrupt_primary_keeps_last_good_backup(tmp_path):
    path, store = _private_config_store(tmp_path)
    original = {"relay_id": "r", "desktop_token": "private"}
    store.write(original)
    store.write({**original, "pairing_code": "654321"})
    path.write_text("", encoding="utf-8")

    store.write({**original, "pairing_code": "123456"})

    backup = path.with_name(path.name + ".bak")
    assert json.loads(backup.read_text(encoding="utf-8")) == original


@pytest.mark.parametrize(
    "change",
    [
        {"relay_id": "new"},
        {"desktop_token": "new-private"},
        {"relay_base_url": "https://other.invalid/"},
    ],
)
@pytest.mark.parametrize("damaged", [False, True])
def test_config_component_does_not_restore_previous_binding(tmp_path, change, damaged):
    path, store = _private_config_store(tmp_path)
    original = {"relay_id": "old", "desktop_token": "old-private"}
    store.write(original)
    store.write({**original, "paired": True})
    if damaged:
        path.write_bytes(b"\xff")
    updated = {**original, **change}
    store.write(updated)
    assert store.read() == updated
    path.write_bytes(b"\xff")
    _, reopened = _private_config_store(tmp_path)
    assert reopened.read() == {}


def test_config_component_backup_invalidation_failure_blocks_new_binding(monkeypatch, tmp_path):
    path, store = _private_config_store(tmp_path)
    original = {"relay_id": "old", "desktop_token": "old-private"}
    store.write(original)
    store.write({**original, "paired": True})
    previous = path.read_bytes()
    backup = path.with_name(path.name + ".bak")
    unlink = type(path).unlink

    def deny_backup(self, *args, **kwargs):
        if self == backup:
            raise PermissionError("synthetic backup invalidation failure")
        return unlink(self, *args, **kwargs)

    monkeypatch.setattr(type(path), "unlink", deny_backup)
    with pytest.raises(PermissionError, match="synthetic backup invalidation failure"):
        store.write({**original, "relay_id": "new"})
    assert path.read_bytes() == previous


def test_config_component_batch_receipts_write_once_and_preserve_concurrent_rows(
    tmp_path, monkeypatch
):
    from app.application.desktop_relay.protocols import RelayBinding

    path, store = _private_config_store(tmp_path)
    original = {"relay_id": "r", "desktop_token": "synthetic"}
    rows = {str(i): {"state": "pending", "result": {"ct": "synthetic"}} for i in range(300)}
    store.write({**original, "pending_result_receipts": rows})
    binding = RelayBinding.from_config(original, "https://relay.invalid/")
    changed = {**rows["0"], "last_attempt": 1}
    assert store.update_receipt(binding, "0", rows["0"], changed)
    writes = []
    atomic = store._write_atomic

    def record(target, payload):
        writes.append(target)
        atomic(target, payload)

    monkeypatch.setattr(store, "_write_atomic", record)
    changes = {key: (row, {"state": "expired"}) for key, row in rows.items()}
    assert store.update_receipts(binding, changes) == set(rows) - {"0"}
    assert writes == [path.with_name(path.name + ".bak"), path]
    saved = store.read()["pending_result_receipts"]
    assert saved == {**{key: {"state": "expired"} for key in rows}, "0": changed}
    assert not store.update_receipts(
        RelayBinding("other", "synthetic", "https://relay.invalid/"), changes
    )
    assert not store.update_receipts(binding, changes)
    assert len(writes) == 2
