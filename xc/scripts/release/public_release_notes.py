#!/usr/bin/env python3
"""One public release-note projection, not a download or acceptance authority."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
from datetime import date, timedelta
from pathlib import Path

_CUSTOMER = re.compile(r"太阳鸟(?:等)?|sunbird", re.I)
_FIELDS = ("product", "version", "kind", "publication_state", "date", "title", "channel")
_STATES = {"candidate", "accepted", "published", "withdrawn", "unknown"}
_CATEGORY = re.compile(r"^(新增|优化|修复|安全|架构|移除|交付)：(.+)$")
_PRIVATE = re.compile(r"https?://|[<>\x60]|[a-f0-9]{40,64}|#[0-9]+|太阳鸟|sunbird", re.I)


_RECEIPT_TERMS = {
    "source_sha": "源码版本",
    "build_run_id": "构建记录",
    "artifact_sha256": "安装包校验值",
    "deliveries": "交付记录",
    "provenance": "来源记录",
    "integrated_main": "主干合入记录",
}
_RECEIPT_TERM = re.compile(r"\b(?:" + "|".join(_RECEIPT_TERMS) + r")\b", re.I | re.ASCII)


def _public_note(note: str) -> str:
    return _RECEIPT_TERM.sub(lambda match: _RECEIPT_TERMS[match.group().lower()],
                             _CUSTOMER.sub("相关客户", note))


def public_history(rows: list[dict]) -> list[dict]:
    """Allowlist presentation fields; omit internal receipts and provenance."""
    result = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("version"), str):
            raise ValueError("invalid release history identity")
        out = {key: _CUSTOMER.sub("相关客户", row[key])
               for key in _FIELDS if isinstance(row.get(key), str)}
        if out.get("publication_state") not in _STATES:
            out["publication_state"] = "unknown"
        for key in ("notes", "platforms"):
            if isinstance(row.get(key), list):
                out[key] = [(_public_note(item) if key == "notes" else _CUSTOMER.sub("相关客户", item))
                            for item in row[key]
                            if isinstance(item, str) and item.strip()]
        result.append(out)
    return result


def render_projection(catalog: dict) -> str:
    return json.dumps({"schema": "xcagi.release_history.public/v1",
                       "release_history": public_history(catalog["release_history"])},
                      ensure_ascii=False, indent=2) + "\n"


def render_site_pages(site: Path, projection: str) -> dict[str, str]:
    """Use the same product-history formatter for static HTML and live refresh."""
    renderer = Path(__file__).with_name("render_public_history.cjs")
    output = subprocess.run(
        ["node", str(renderer), str(site.resolve() / "release-data.js")],
        input=projection, text=True, capture_output=True, check=True,
    )
    snapshot = json.loads(output.stdout)
    pages = {}
    for name in ("index.html", "download.html", "download-releases.html"):
        content = (site / name).read_text(encoding="utf-8")
        slots = {"SUMMARY": snapshot["latest"] or "查看历史记录"}
        if name == "download-releases.html":
            slots["CARDS"] = "\n" + snapshot["cards"] + "\n"
        for slot, value in slots.items():
            begin, end = f"<!-- BEGIN RELEASE {slot} -->", f"<!-- END RELEASE {slot} -->"
            if content.count(begin) != 1 or content.count(end) != 1:
                raise ValueError(f"{name}: missing or duplicate {slot} marker")
            prefix, _, rest = content.partition(begin)
            _, marker, suffix = rest.partition(end)
            if not marker:
                raise ValueError(f"{name}: invalid {slot} markers")
            content = prefix + begin + value + end + suffix
        pages[name] = content
    return pages


def daily_public_notes(project: Path, day: str) -> list[str]:
    """Consume explicitly authored public candidate notes, never raw PRs."""
    prior = (date.fromisoformat(day) - timedelta(days=1)).isoformat()
    report = project / "docs/changelog" / f"{prior}.md"
    if not report.is_file():
        return []
    text = report.read_text(encoding="utf-8")
    if not text.startswith(f"# XCAGI 每日更新日志 · {prior}\n"):
        return []
    headings = re.split(r"(?m)^## ", text)
    sections = [section.splitlines()[1:] for section in headings[1:]
                if section.splitlines() and section.splitlines()[0].strip() == "对外候选说明"]
    if len(sections) != 1:
        return []
    notes = []
    for line in sections[0]:
        line = line.strip()
        if not line:
            continue
        if not line.startswith("- "):
            return []
        note = line[2:].strip()
        if not _CATEGORY.fullmatch(note) or len(note) > 200 or _PRIVATE.search(note):
            return []
        if note not in notes:
            notes.append(note)
    return notes if len(notes) <= 30 else []


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--site-dir", type=Path, help="Also update or verify static release sections")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    content = render_projection(json.loads(args.catalog.read_text(encoding="utf-8")))
    views = {args.output: content}
    if args.site_dir:
        views.update({args.site_dir / name: html for name, html in render_site_pages(args.site_dir, content).items()})
    for path, expected in views.items():
        if args.check:
            if not path.is_file() or path.read_text(encoding="utf-8") != expected:
                raise SystemExit(f"public release history projection is missing or stale: {path}")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(expected, encoding="utf-8")


if __name__ == "__main__":
    main()
