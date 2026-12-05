"""Focused regression for version projection and immutable evidence boundaries."""

from pathlib import Path

from scripts.dev import verify_version_anchors as anchors
from scripts.dev import version_sync


def test_single_product_version_drives_toolchain(monkeypatch, tmp_path: Path):
    (tmp_path / "VERSION.md").write_text(
        "| **XCAGI 稳定产品版本** | `2.3.4.5` |\n"
        "| **工具链兼容版本** | `1.0.0` |\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(anchors, "REPO_ROOT", tmp_path)
    assert anchors.canonical_version() == "2.3.4.5"
    assert anchors.toolchain_version() == "2.3.4"


def test_version_projection_only_replaces_captured_value():
    source = 'default: "1.0.0.7"\noptions: ["1.0.0.7"]'
    pattern = r'default:[\s\S]*?options:\s*\["([\d.]+)"\]'
    result, changed = version_sync._replace_version_in_text(source, pattern, "1.0.0.8")
    assert changed
    assert result == 'default: "1.0.0.7"\noptions: ["1.0.0.8"]'


def test_sync_rejects_independent_version_overrides(monkeypatch):
    monkeypatch.setattr(version_sync, "_canonical_version", lambda: "1.0.0.7")
    assert version_sync.sync(apply=True, override_version="1.0.0.8") == 2
    assert version_sync.sync(apply=False, override_toolchain_version="9.9.9") == 2


def test_candidate_projections_do_not_relabel_original_receipts(monkeypatch, tmp_path):
    catalog = tmp_path / "config/download_release.json"
    catalog.parent.mkdir()
    catalog.write_text(
        '{\n'
        '  "version_lock": "1.0.0.7",\n'
        '  "download_version": "1.0.0.7",\n'
        '  "marketing_version": "1.0.0.7",\n'
        '  "android_version": "1.0.0.0",\n'
        '  "artifacts": {"enterprise": {\n'
        '      "win": "XCAGI-Enterprise-Setup-1.0.0.7-x64.exe",\n'
        '      "mac_arm64": "XCAGI-Enterprise-1.0.0.7-mac-arm64.dmg",\n'
        '      "mac_x64": "XCAGI-Enterprise-1.0.0.7-mac-x64.dmg"\n'
        '  }},\n'
        '  "release_history": [{"version": "1.0.0.7"}]\n'
        '}\n',
        encoding="utf-8",
    )
    import json

    before = json.loads(catalog.read_text(encoding="utf-8"))
    monkeypatch.setattr(version_sync, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(version_sync, "_canonical_version", lambda: "1.0.0.8")
    monkeypatch.setattr(
        version_sync, "ANCHORS", [a for a in anchors.ANCHORS if a[0] == "config/download_release.json"]
    )
    assert version_sync.sync(apply=True) == 0
    after = json.loads(catalog.read_text(encoding="utf-8"))
    assert all(after[k] == "1.0.0.8" for k in ("version_lock", "download_version", "marketing_version"))
    assert all("1.0.0.8" in name for name in after["artifacts"]["enterprise"].values())
    assert after["android_version"] == before["android_version"]
    assert after["release_history"] == before["release_history"]
    assert not any(a[0] == "desktop/resources/build-info.json" for a in anchors.ANCHORS)
