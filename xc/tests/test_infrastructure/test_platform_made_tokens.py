import json
import stat
from pathlib import Path

import pytest

from app.infrastructure.billing import platform_made_tokens as tokens
from app.infrastructure.billing.platform_made_tokens import build_public_snapshot


def test_public_breakdown_preserves_collector_key_and_total():
    summary = {
        "sources": {"codex": {"available": True, "total_tokens": 37}},
        "grand_total_tokens": 37,
    }
    snapshot = build_public_snapshot(summary)
    source = next(item for item in snapshot["sources"] if item["key"] == "codex")
    assert source["available"] and source["total_tokens"] == 37
    assert source["label"] == "Xiaox"
    assert (
        sum(item["total_tokens"] for item in snapshot["sources"])
        == snapshot["platform_made_tokens"]
    )


def test_default_publishes_only_aggregate_fields_outside_checkout(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    legacy = checkout / "成都修茈科技有限公司/data/platform_made_tokens.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_bytes(b"historical bytes\r\n")
    monkeypatch.setattr(
        tokens, "__file__", str(checkout / "xc/app/infrastructure/billing/platform_made_tokens.py")
    )
    monkeypatch.delenv("XIUCI_PLATFORM_MADE_TOKENS_PATH", raising=False)
    assert tokens.public_snapshot_path() == Path(
        "/var/lib/xcmax-public/data/platform_made_tokens.json"
    )
    live = tmp_path / "persisted-site"
    monkeypatch.setattr(tokens, "_PUBLIC_SITE_ROOT", live)
    summary = {
        "grand_total_tokens": 37,
        "sources": {"codex": {"available": True, "total_tokens": 37, "by_model": "private-detail"}},
        "session": "private-detail",
    }
    target = tokens.write_public_snapshot(summary)
    assert target == live / "data/platform_made_tokens.json"
    public = tokens.read_public_snapshot()
    assert public == json.loads(target.read_bytes())
    assert public["platform_made_tokens"] == 37
    assert set(public["sources"][0]) == {"key", "label", "available", "total_tokens", "estimated"}
    assert b"private-detail" not in target.read_bytes()
    assert legacy.read_bytes() == b"historical bytes\r\n"


def test_explicit_location_preserves_existing_mode_and_failed_publish(tmp_path, monkeypatch):
    default_root = tmp_path / "default"
    monkeypatch.setattr(tokens, "_PUBLIC_SITE_ROOT", default_root)
    target = tmp_path / "shared" / "snapshot.json"
    target.parent.mkdir()
    target.write_bytes(b"old")
    target.chmod(0o640)
    existing_mode = stat.S_IMODE(target.stat().st_mode)
    monkeypatch.setenv("XIUCI_PLATFORM_MADE_TOKENS_PATH", str(target))
    assert tokens.write_public_snapshot({"grand_total_tokens": 11}) == target
    assert tokens.read_public_snapshot()["platform_made_tokens"] == 11
    assert stat.S_IMODE(target.stat().st_mode) == existing_mode
    previous = target.read_bytes()

    def reject_replace(self, destination):
        assert self.parent.parent == destination.parent
        assert json.loads(self.read_bytes())["platform_made_tokens"] == 22
        assert destination.read_bytes() == previous
        raise OSError("read-only publication")

    monkeypatch.setattr(Path, "replace", reject_replace)
    with pytest.raises(OSError, match="read-only publication"):
        tokens.write_public_snapshot({"grand_total_tokens": 22})
    assert target.read_bytes() == previous
    assert list(target.parent.iterdir()) == [target]
    assert not default_root.exists()
