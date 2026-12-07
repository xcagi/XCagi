import json
from pathlib import Path

from scripts.release.public_release_notes import daily_public_notes, render_projection

ROOT = Path(__file__).resolve().parents[3]


def test_public_projection_matches_catalog():
    source = json.loads((ROOT / "xc/config/download_release.json").read_text())
    expected = render_projection(source)
    assert (ROOT / "成都修茈科技有限公司/data/release-history.json").read_text() == expected
    assert "太阳鸟" not in expected and "sunbird" not in expected.lower()
    assert "provenance" not in expected and "deliveries" not in expected
    assert "integrated_main" not in expected
    assert len(json.loads(expected)["release_history"]) == len(source["release_history"])


def test_daily_summary_explicit_and_bounded(tmp_path):
    path = tmp_path / "docs/changelog/2026-12-06.md"
    path.parent.mkdir(parents=True)
    path.write_text(
        "# XCAGI 每日更新日志 · 2026-12-06\n\n"
        "## 对外候选说明\n\n- 新增：任务进度展示。\n- 新增：任务进度展示。\n"
        "- 修复：重复请求处理。\n\n## 内部证据\n- 私有客户和内部链接\n",
        encoding="utf-8",
    )
    assert daily_public_notes(tmp_path, "2026-12-07") == [
        "新增：任务进度展示。", "修复：重复请求处理。"
    ]
    assert daily_public_notes(tmp_path, "2026-12-08") == []
    path.write_text(
        "# XCAGI 每日更新日志 · 2026-12-06\n\n"
        "## 对外候选说明\n- 修复：内部详情 https://private.example/path\n",
        encoding="utf-8",
    )
    assert daily_public_notes(tmp_path, "2026-12-07") == []
