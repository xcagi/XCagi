from __future__ import annotations

import json
import os
import re
import runpy
from pathlib import Path

from scripts.release.public_site_pointer_targets import pointer_targets
from tests.public_site_contract import (
    market_site_script,
    site_contract_root,
    site_deploy_workflow,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _assert_public_pointer_route(config: str) -> None:
    block = re.search(r"location\s+=\s+/download-release\.json\s*\{([^{}]*)}", config)
    assert block, "Missing exact /download-release.json route"
    targets = pointer_targets(os.environ.get("XCMAX_PUBLIC_SITE_LIVE_ROOTS", ""))
    directives = block.group(1)
    assert any(
        re.search(r"\balias\s+" + re.escape(target) + r"\s*;", directives)
        or re.search(r"\broot\s+" + re.escape(str(Path(target).parent)) + r"\s*;", directives)
        for target in targets
    ), "Published pointer and nginx route must use the same configured directory"
    assert re.search(
        r"location\s+=\s+/download-windows-hotfix\.json\s*\{[^{}]*"
        r"alias\s+/var/www/update/releases/stable/enterprise/download-windows-hotfix\.json;",
        config,
    )



def test_versioned_public_download_routes_are_not_pinned_to_a_retired_release() -> None:
    snippet = (
        site_contract_root()
        / "deploy"
        / "nginx"
        / "snippets"
        / "xcagi-cos-alias.inc.conf"
    ).read_text(encoding="utf-8")

    assert "location ~ ^/xcagi-v[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+/" in snippet
    assert "{3}" not in snippet
    assert "root /var/www;" in snippet
    assert "try_files $uri =404;" in snippet
    _assert_public_pointer_route(snippet)


def test_standalone_vhost_uses_the_same_versioned_public_download_contract() -> None:
    config = (site_contract_root() / "nginx-xiu-ci-root.conf").read_text(
        encoding="utf-8"
    )

    assert "location ~ ^/xcagi-v[0-9]+\\.[0-9]+\\.[0-9]+\\.[0-9]+/" in config
    assert "{3}" not in config
    _assert_public_pointer_route(config)


def test_corporate_deploy_syncs_the_versioned_download_snippet_before_nginx_reload() -> None:
    workflow = site_deploy_workflow().read_text(
        encoding="utf-8"
    )
    sync_script = (
        site_contract_root() / "deploy" / "scripts" / "sync-nginx-xiu-ci-snippets.sh"
    ).read_text(encoding="utf-8")

    assert 'bash "${SITE_ROOT}/deploy/scripts/sync-nginx-xiu-ci-snippets.sh"' in workflow
    assert 'git -C "${REMOTE_ROOT}" reset --hard "origin/${BRANCH}"' in workflow
    assert "exact server worktree sha=${DEPLOY_SHA}" in workflow
    assert "xcagi-cos-alias.inc.conf" in sync_script
    assert "merge-nginx-xiu-ci-snippets.py" in sync_script


def test_site_refreshes_preserve_a_verified_desktop_release_pointer() -> None:
    workflow = site_deploy_workflow().read_text(
        encoding="utf-8"
    )
    auto_update = market_site_script("xcmax-site-auto-update.sh").read_text(encoding="utf-8")

    assert 'cp -f "${GIT_SITE}/download-release.json"' not in workflow
    assert "preserving release-managed download-release.json" in workflow
    assert "preserving release-managed download-windows-hotfix.json" in workflow
    assert "seed_src=" not in auto_update
    assert "保留发布流程管理的 download-release.json" in auto_update
    assert "保留发布流程管理的 download-windows-hotfix.json" in auto_update
    assert '"${GIT_SITE}/release-data.js"' in workflow
    assert '"$git_site"/release-data.js' in auto_update


def test_release_page_focuses_on_product_history_and_delegates_downloads() -> None:
    page = (site_contract_root() / "download-releases.html").read_text()
    assert '<script src="/release-data.js"></script>' in page
    assert "innerHTML" not in page
    assert "fetchJson('/data/release-history.json')" in page
    formatter = (site_contract_root() / "release-data.js").read_text()
    assert "releases.productHistory(projection.release_history)" in page
    assert "releases.watch(render, readHistoryPage)" in page
    assert "productNotes(release)" in formatter
    assert "研发进展 · 尚未正式发布" not in page
    assert "<!-- BEGIN RELEASE CARDS -->" in page
    assert '<article class="release-card">' in page
    assert "history[0]" not in page and "fallbackHistory" not in page
    assert "href=\"/download\"" in page
    for internal_display in ("current-platforms", "history-filter", "fetchJson('/download-release.json')",
                             "fetchJson('/download-windows-hotfix.json')", "releases.view(", "artifact.url"):
        assert internal_display not in page



def test_download_pages_share_bounded_interim_and_artifact_identity_validation() -> None:
    site = REPO_ROOT / "成都修茈科技有限公司"
    validator = (site / "release-data.js").read_text()
    page = (site / "download.html").read_text()
    assert '<script src="/release-data.js"></script>' in page
    assert "releases.view(" in page
    assert "innerHTML" not in page
    assert "Date.parse(hotfix.risk_acceptance.expires_at) > Date.now()" in validator
    assert "hotfix.stable_auto_update !== false" in validator
    assert "hotfix.version !== version" in validator
    assert "manifest.git_sha !== pointer.git_sha" in validator
    assert "manifest.release_id !== pointer.release_id" in validator
    assert "Number.isSafeInteger(artifact.size)" in validator
    assert "artifact.url !== base + '/enterprise/' + hotfix.git_sha" in validator


def test_history_projection_preserves_canonical_records_without_rewriting_current_pointer() -> None:
    source = json.loads((REPO_ROOT / "xc/config/download_release.json").read_text())
    history = json.loads((site_contract_root() / "data/release-history.json").read_text())
    project = runpy.run_path(
        str(site_contract_root() / "scripts/build_capability_center.py")
    )["public_projection"]
    assert history["release_history"] == project(source["release_history"], set())
    assert "太阳鸟行业考勤归并与企业交付可见" in [
        entry["title"] for entry in source["release_history"]
    ]
    public_text = json.dumps(history, ensure_ascii=False).casefold()
    assert "太阳鸟" not in public_text and "sunbird" not in public_text
    page = (site_contract_root() / "download-releases.html").read_text()
    assert "history.unshift" not in page and "hotfix.release" not in page
    assert "fetchJson('/download-windows-hotfix.json')" not in page


def test_crawl_files_follow_public_200_urls_and_are_published() -> None:
    import xml.etree.ElementTree as ET

    site = REPO_ROOT / "成都修茈科技有限公司"
    ns = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    locs = [
        node.text.strip()
        for node in ET.parse(site / "sitemap.xml").getroot().findall("s:url/s:loc", ns)
    ]
    assert locs[0] == "https://xiu-ci.com/"
    assert {
        "https://xiu-ci.com/index.html",
        "https://xiu-ci.com/services.html",
        "https://xiu-ci.com/case-coating.html",
        "https://xiu-ci.com/case-manufacture.html",
        "https://xiu-ci.com/honors.html",
    }.isdisjoint(locs)
    for required in (
        "https://xiu-ci.com/pricing.html",
        "https://xiu-ci.com/developer.html",
        "https://xiu-ci.com/download",
        "https://xiu-ci.com/download/releases",
        "https://xiu-ci.com/capabilities/",
    ):
        assert required in locs
    robots = (site / "robots.txt").read_text(encoding="utf-8")
    assert "Disallow: /\n" not in robots
    assert "Allow: /" in robots
    assert "Sitemap: https://xiu-ci.com/sitemap.xml" in robots


def test_external_site_submission_and_published_search_metadata() -> None:
    site = site_contract_root()
    submitted = (site / "baidu_urls.txt").read_text(encoding="utf-8")
    assert "honors.html" not in submitted and "services.html" not in submitted
    for page, canonical in (
        ("visualization.html", "https://xiu-ci.com/visualization"),
        ("world-will.html", "https://xiu-ci.com/world-will"),
        ("download-breakpoints.html", "https://xiu-ci.com/download/breakpoints"),
        ("download-goals.html", "https://xiu-ci.com/download/goals"),
    ):
        text = (site / page).read_text(encoding="utf-8")
        assert f'rel="canonical" href="{canonical}"' in text
        assert f'property="og:url" content="{canonical}"' in text
    workflow = site_deploy_workflow().read_text(encoding="utf-8")
    updater = market_site_script("xcmax-site-auto-update.sh").read_text(
        encoding="utf-8"
    )
    for name in ("robots.txt", "sitemap.xml", "baidu_urls.txt", "BingSiteAuth.xml"):
        assert f'"${{GIT_SITE}}/{name}"' in workflow
        assert f'"$git_site"/{name}' in updater


def test_macos_release_builds_are_separate_from_authorized_frozen_pair_promotion() -> None:
    workflows = REPO_ROOT / "xc/.github/workflows"
    build = (workflows / "release-desktop-mac-ota.yml").read_text()
    promote = (workflows / "fix-mac-update-feed.yml").read_text()
    legacy = (workflows / "publish-macos-download-center.yml").read_text()
    script = (REPO_ROOT / "xc/scripts/package/publish-macos-download-center.sh").read_text()
    assert "default: true" in build and "Build-only lane" in build
    assert "publish-macos-download-center.sh" not in build
    assert "arm64_run_id:" in promote and "x64_run_id:" in promote
    assert "default: false" in promote and "verify_security_scan_pair.py" in promote
    assert "MACOS_FROZEN_PAIR_AUTHORIZED_SHA" in promote
    assert "exit 1" in legacy and "Use Fix macOS update feed" in legacy
    assert "ssh " not in legacy
    assert "release_ready == false" in script
    assert "--official-download-base" in script
    assert "--dry-run" in script and "XCAGI_MAC_PUBLICATION_AUTHORIZED_SHA" in script
