import json
from pathlib import Path

from scripts.release.public_release_notes import daily_public_notes, public_history, render_projection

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


def test_public_receipt_terms_preserve_candidate_warning():
    note = ("登记 source_sha、build_run_id、artifact_sha256；未登记 deliveries，"
            "不提供下载地址，不代表正式发布或 OTA 可用。")
    row = {"version": "1.0.0.7", "publication_state": "candidate",
           "notes": [note, "PROVENANCE、integrated_main", "SHA-256"],
           "platforms": ["HarmonyOS"], "deliveries": []}
    public = public_history([row])[0]
    assert public["notes"] == [
        "登记 源码版本、构建记录、安装包校验值；未登记 交付记录，不提供下载地址，不代表正式发布或 OTA 可用。",
        "来源记录、主干合入记录", "SHA-256",
    ]
    assert public["publication_state"] == "candidate"
    assert public["platforms"] == ["HarmonyOS"]
    assert "deliveries" not in public and row["notes"][0] == note
