"""Public files in a dashboard release, shared by the HTTP mount and publisher."""

from __future__ import annotations

import os
import tarfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlsplit

DEFAULT_DASHBOARD_ROOT = "/var/lib/xcagi-dashboard/current"

DASHBOARD_FILES = frozenset(
    {
        "XCAGI-Full-Pipeline.html",
        "XCAGI-Five-Line.html",
        "tree-worker.js",
        "six_line_employee_map.json",
        "xcmax-pytest-coverage.json",
        "xc/metrics/coverage-dual-summary.json",
        "xc/docs/evidence/m0-evidence-manifest.json",
    }
    | {
        "docs/xcagi-dashboard/" + name
        for name in (
            "admin-tokens.css",
            "dashboard.css",
            "api-base.js",
            "app.js",
            "arch-graph-draw.js",
            "daily_digest_node_employees.json",
            "employee_labels_zh.json",
            "emp-wf-action-items.js",
            "emp-wf-node-staff.js",
            "emp-wf-pan-zoom.js",
            "emp-wf-radial-graph.js",
            "emp-wf-stage-artifacts.js",
            "emp-wf-surface-audit.js",
            "event-arch-graph.js",
            "event-merged-arch-graph.js",
            "event-rail-ui.js",
            "event-workflow-snake.js",
            "mon-ai-biz.js",
            "mon-live-dash.js",
            "mon-m0-evidence.js",
            "time_rail_workflow_graph.json",
            "tree-worker.js",
            "vendor/dagre.min.js",
            "xcagi-dashboard-sot.js",
        )
    }
    | {
        f".cache/xcmax/xcmax-{name}.json"
        for name in (
            "tree-data",
            "step-employee-coverage",
            "line-coverage",
            "path-employee-coverage",
            "pytest-coverage",
        )
    }
    | {
        f"xc/config/{name}.json"
        for name in ("release_train", "six_line_event_routes", "six_line_employee_map")
    }
    | {
        f"xc/docs/evidence/slo/grafana-{kind}-m0-{name}-202606.png"
        for kind in ("local", "staging")
        for name in ("api-availability", "db-mod-sqlite-copies", "ai-chat-p95", "neurobus-delivery")
    }
    | {
        f"xc/docs/evidence/mod/{name}.png"
        for name in ("01-listing", "02-store-page", "03-payment", "04-activated")
    }
)


def dashboard_root() -> Path:
    configured = (os.environ.get("XCAGI_DASHBOARD_ASSETS_ROOT") or "").strip()
    return Path(configured or DEFAULT_DASHBOARD_ROOT).expanduser().resolve()


class _PageResources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.base_href = None
        self.urls = []

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        if tag == "base" and self.base_href is None and "href" in attrs:
            self.base_href = attrs["href"] or ""
        elif tag == "script" and attrs.get("src"):
            self.urls.append(attrs["src"])
        elif tag == "link" and "stylesheet" in (attrs.get("rel") or "").lower().split():
            if attrs.get("href"):
                self.urls.append(attrs["href"])

    def local_paths(self, page):
        mount = "/xcmax-dashboard/"
        base = urljoin(mount + page, self.base_href or "")
        for url in self.urls:
            target = urlsplit(urljoin(base, url))
            if not target.scheme and not target.netloc and target.path.startswith(mount):
                yield unquote(target.path[len(mount):])


def write_dashboard_archive(directory: Path, archive: Path) -> None:
    root = directory.resolve(strict=True)
    files = {}
    for relative in sorted(DASHBOARD_FILES):
        path = root / relative
        if path.resolve() == path and path.is_file():
            files[relative] = path

    for required in ("XCAGI-Full-Pipeline.html", "docs/xcagi-dashboard/app.js"):
        if required not in files:
            raise ValueError(f"missing dashboard release file: {required}")
    for page, path in files.items():
        if page.endswith(".html"):
            resources = _PageResources()
            resources.feed(path.read_text(encoding="utf-8-sig"))
            resources.close()
            missing = sorted(set(resources.local_paths(page)).difference(files))
            if missing:
                raise ValueError(f"{page}: missing dashboard release files: {', '.join(missing)}")
    with tarfile.open(archive, "w:gz") as output:
        for relative, path in files.items():
            output.add(path, arcname=relative, recursive=False)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Package the public files of a dashboard release")
    parser.add_argument("directory", type=Path)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    write_dashboard_archive(args.directory, args.archive)
