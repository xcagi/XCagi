"""Regression for the offline routing trainer's weight receipt."""

import hashlib
import json
from types import SimpleNamespace

import pytest

from scripts.dev import train_routing_policy as trainer


@pytest.mark.parametrize("size", [0, 8192, 8193, 1048577])
@pytest.mark.parametrize("make_active", [False, True])
def test_saved_policy_receipt_hashes_exact_weight_bytes(tmp_path, monkeypatch, size, make_active):
    payload = (bytes(range(256)) * ((size + 255) // 256))[:size]
    model = SimpleNamespace(state_dict=lambda: payload)
    fake_torch = SimpleNamespace(save=lambda state, path: path.write_bytes(state))
    monkeypatch.setattr(trainer, "_import_torch", lambda: (fake_torch, None))
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps({"active_version": "1", "policies": [{"version": "1"}]}),
        encoding="utf-8",
    )

    entry = trainer.save_policy(model, manifest_path, [0.1], [0.9], 4, 2, make_active)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert (tmp_path / entry["path"]).read_bytes() == payload
    assert entry["sha256"] == hashlib.sha256(payload).hexdigest()
    assert manifest["policies"] == [{"version": "1"}, entry]
    assert manifest["active_version"] == ("2" if make_active else "1")


def test_missing_weight_does_not_write_manifest_receipt(tmp_path, monkeypatch):
    model = SimpleNamespace(state_dict=lambda: {})
    fake_torch = SimpleNamespace(save=lambda state, path: None)
    monkeypatch.setattr(trainer, "_import_torch", lambda: (fake_torch, None))
    manifest_path = tmp_path / "manifest.json"
    original = '{"active_version":"1","policies":[{"version":"1"}]}'
    manifest_path.write_text(original, encoding="utf-8")

    with pytest.raises(FileNotFoundError):
        trainer.save_policy(model, manifest_path, [], [], 1, 0, True)

    assert manifest_path.read_text(encoding="utf-8") == original
