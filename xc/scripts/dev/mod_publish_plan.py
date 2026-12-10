#!/usr/bin/env python3
"""Resolve exact-main Mod sources and require a real release version change."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any, Callable

XC_ROOT = Path(__file__).resolve().parents[2]
if str(XC_ROOT) not in sys.path:
    sys.path.insert(0, str(XC_ROOT))
from app.mod_source_layout import MOD_SOURCE_LAYERS

ROOTS = ("xc/mods/_employees", "xc/mods_admin/_employees", "xc/mods", "xc/XCAGI/mods")


def run(root: Path, *command: str) -> str:
    return subprocess.run(
        command, cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def version(value: Any) -> tuple[int, ...]:
    value = str(value or "")
    if not re.fullmatch(
        r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))?", value
    ):
        raise ValueError(
            "automatic releases require a three/four-part numeric stable manifest.version"
        )
    parts = tuple(map(int, value.split(".")))
    return parts + (0,) * (4 - len(parts))


def source_root(path: str) -> str | None:
    parts = PurePosixPath(path).parts
    if ".." in parts:
        return None
    for prefix in ROOTS:
        base = PurePosixPath(prefix).parts
        if parts[: len(base)] != base or len(parts) <= len(base) + 1:
            continue
        index = len(base)
        if parts[index] in MOD_SOURCE_LAYERS and len(parts) > index + 2:
            layer = parts[index]
            mod_id = parts[index + 1]
            if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", mod_id):
                return f"{prefix}/{layer}/{mod_id}"
            continue
        mod_id = parts[index]
        if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", mod_id):
            return f"{prefix}/{mod_id}"
    return None


def source_candidates(pkg_id: str) -> list[str]:
    return [
        candidate
        for prefix in ROOTS
        for candidate in (
            f"{prefix}/{pkg_id}",
            *(f"{prefix}/{layer}/{pkg_id}" for layer in MOD_SOURCE_LAYERS),
        )
    ]


def source_rank(source: str) -> int:
    for index, prefix in enumerate(ROOTS):
        if source == f"{prefix}/{PurePosixPath(source).name}":
            return index * 10
        for layer_index, layer in enumerate(MOD_SOURCE_LAYERS):
            if source == f"{prefix}/{layer}/{PurePosixPath(source).name}":
                return index * 10 + layer_index + 1
    return 999


def verify_ignored_package_files(root: Path, source: str) -> None:
    """Reject ignored files that the existing package builder would actually archive."""
    from scripts.build_mod import _exclude_path

    ignored = run(
        root, "git", "ls-files", "-z", "--others", "--ignored",
        "--exclude-standard", "--", source,
    ).split("\0")
    for path in filter(None, ignored):
        rel = Path(path).relative_to(source).as_posix()
        if not _exclude_path(rel) and not rel.startswith("META-INF/"):
            raise ValueError(f"ignored file would enter publication package: {path}")


def discover(
    root: Path,
    source_sha: str,
    mod_id: str = "",
    *,
    eligible: Callable[[str, dict[str, Any]], bool] | None = None,
    base_sha: str = "",
) -> list[dict[str, str]]:
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ValueError("source_sha must be an exact 40-character lowercase SHA")
    if run(root, "git", "rev-parse", "HEAD") != source_sha:
        raise ValueError("checkout HEAD does not match source_sha")
    run(root, "git", "merge-base", "--is-ancestor", source_sha, "refs/remotes/origin/main")
    if base_sha:
        if not re.fullmatch(r"[0-9a-f]{40}", base_sha):
            raise ValueError("base_sha must be an exact 40-character lowercase SHA")
        run(root, "git", "merge-base", "--is-ancestor", base_sha, source_sha)
    # A matching HEAD alone does not bind a local publication plan to Git objects.
    if run(
        root, "git", "status", "--porcelain=v1", "--untracked-files=all", "--",
        *ROOTS, "xc/config/duty_roster.json",
    ):
        raise ValueError("publication source or duty roster differs from source_sha")
    tracked = set(
        run(root, "git", "ls-tree", "-r", "--name-only", source_sha, "--", *ROOTS).splitlines()
    )
    parent = base_sha or run(root, "git", "rev-parse", f"{source_sha}^1")
    # Git quotes paths containing non-ASCII or control characters by default.
    # NUL delimiters preserve the actual path and therefore the package version guard.
    # Treat renames as deletion plus addition: a cross-package move changes both packages.
    paths = [
        path
        for path in run(
            root, "git", "diff", "--name-only", "-z", "--no-renames", parent, source_sha
        ).split("\0")
        if path
    ]
    sources = {candidate for path in paths if (candidate := source_root(path))}
    if mod_id:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", mod_id):
            raise ValueError("invalid mod_id")
        sources = {
            candidate
            for candidate in source_candidates(mod_id)
            if f"{candidate}/manifest.json" in tracked
        }
        if not sources:
            raise ValueError("requested mod_id has no source manifest")
    result: dict[str, dict[str, str]] = {}
    for source in sorted(sources):
        manifest_path = f"{source}/manifest.json"
        if manifest_path not in tracked:
            continue  # Deleted or untracked packages cannot be published.
        manifest = json.loads(run(root, "git", "show", f"{source_sha}:{manifest_path}"))
        pkg_id = manifest.get("id")
        if pkg_id != Path(source).name:
            raise ValueError(f"manifest.id does not match source directory: {source}")
        if eligible is not None and not eligible(source, manifest):
            continue
        current = version(manifest.get("version"))
        previous = subprocess.run(
            ["git", "show", f"{parent}:{source}/manifest.json"],
            cwd=root,
            capture_output=True,
            text=True,
            check=False,
        )
        previous_source = source
        if previous.returncode != 0:
            for candidate in source_candidates(pkg_id):
                previous = subprocess.run(
                    ["git", "show", f"{parent}:{candidate}/manifest.json"],
                    cwd=root,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if previous.returncode == 0:
                    previous_source = candidate
                    break
        changed = any(source_root(path) == source for path in paths)
        if previous.returncode == 0 and changed:
            if previous_source != source and run(
                root, "git", "rev-parse", f"{parent}:{previous_source}"
            ) == run(root, "git", "rev-parse", f"{source_sha}:{source}"):
                continue  # A byte-identical relocation is not a new release.
            old = json.loads(previous.stdout)
            if current <= version(old.get("version")):
                raise ValueError(
                    f"{pkg_id}: source changed without a strictly higher manifest.version; bump the version before publication"
                )
        # Do not publish an updated mirror while the canonical host source is
        # still stale. This also avoids two packages sharing one id/version.
        canonical = next(
            candidate
            for candidate in source_candidates(pkg_id)
            if f"{candidate}/manifest.json" in tracked
        )
        if canonical != source:
            canonical_manifest = json.loads(
                run(root, "git", "show", f"{source_sha}:{canonical}/manifest.json")
            )
            if eligible is not None and not eligible(canonical, canonical_manifest):
                raise ValueError(
                    f"{pkg_id}: canonical source is not eligible for publication: {canonical}"
                )
            if canonical_manifest.get("version") != manifest.get("version") or (
                changed and canonical not in sources
            ):
                raise ValueError(
                    f"{pkg_id}: changed mirror and canonical source disagree; synchronize {canonical}"
                )
        rank = source_rank(source)
        old_row = result.get(pkg_id)
        if old_row is None or rank < int(old_row["rank"]):
            result[pkg_id] = {
                "id": pkg_id,
                "source": source,
                "version": manifest["version"],
                "rank": str(rank),
            }
    for row in result.values():
        verify_ignored_package_files(root, row["source"])
    return [
        {key: value for key, value in row.items() if key != "rank"}
        for _, row in sorted(result.items())
    ]


def verify_required_checks(
    protection: dict, pages: list[dict], statuses: list[list[dict]], source_sha: str
) -> None:
    required = {(name, None) for name in protection.get("contexts", [])}
    required.update((row["context"], row.get("app_id")) for row in protection.get("checks", []))
    if not required:
        raise ValueError("main has no readable required checks; refusing publication")
    checks = [
        row
        for page in pages
        for row in page.get("check_runs", [])
        if row.get("head_sha") == source_sha
    ]
    commits = [row for page in statuses for row in page]
    for name, app_id in required:
        found = [
            row
            for row in checks
            if row.get("name") == name
            and (app_id is None or (row.get("app") or {}).get("id") == app_id)
        ]
        found.sort(key=lambda row: int(row.get("id") or 0))
        states = [row for row in commits if row.get("context") == name]
        states.sort(key=lambda row: int(row.get("id") or 0))
        if found:
            good = (
                found[-1].get("status") == "completed" and found[-1].get("conclusion") == "success"
            )
        else:
            good = app_id is None and bool(states) and states[-1].get("state") == "success"
        if not good:
            raise ValueError(f"required check is not successful at source_sha: {name}")


def public_source_filter(root: Path) -> Callable[[str, dict[str, Any]], bool]:
    """Use the publication policy before building or uploading any source archive."""
    from scripts.dev.publish_modstore import _duty_employee_ids, public_manifest_allowed

    roster = "xc/config/duty_roster.json"
    run(root, "git", "ls-files", "--error-unmatch", roster)
    run(root, "git", "diff", "--exit-code", "HEAD", "--", roster)
    duty_ids = _duty_employee_ids(root / roster)

    def eligible(source: str, manifest: dict[str, Any]) -> bool:
        return (
            source.startswith("xc/mods/")
            and str(manifest.get("id") or "").strip().lower() not in duty_ids
            and str(manifest.get("artifact") or "mod").strip().lower() in {"mod", "employee_pack"}
            and public_manifest_allowed(manifest)
        )

    return eligible



def public_inventory(root: Path, source_sha: str) -> list[dict[str, str]]:
    """Read every canonical public source manifest at the exact main SHA."""
    if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
        raise ValueError("source_sha must be an exact 40-character lowercase SHA")
    if run(root, "git", "rev-parse", "HEAD") != source_sha:
        raise ValueError("checkout HEAD does not match source_sha")
    run(root, "git", "merge-base", "--is-ancestor", source_sha, "refs/remotes/origin/main")
    run(root, "git", "diff", "--exit-code", source_sha, "--", "xc/config/duty_roster.json")
    eligible = public_source_filter(root)
    tracked = set(
        run(root, "git", "ls-tree", "-r", "--name-only", source_sha, "--", *ROOTS).splitlines()
    )
    ids = {
        PurePosixPath(source).name
        for path in tracked
        if (source := source_root(path)) and path == f"{source}/manifest.json"
    }
    rows = []
    for pkg_id in sorted(ids):
        canonical = next(
            source for source in source_candidates(pkg_id)
            if f"{source}/manifest.json" in tracked
        )
        if not canonical.startswith("xc/mods/"):
            continue
        manifest = json.loads(run(root, "git", "show", f"{source_sha}:{canonical}/manifest.json"))
        if not isinstance(manifest, dict) or manifest.get("id") != pkg_id:
            raise ValueError("canonical manifest identity does not match its source")
        if not eligible(canonical, manifest):
            continue
        version(manifest.get("version"))
        rows.append({
            "id": pkg_id, "source": canonical, "version": manifest["version"],
            "artifact": str(manifest.get("artifact") or "mod").strip().lower(),
        })
    return rows


def read_public_category(
    base: str, category: str, read_json: Callable[[str], dict[str, Any]]
) -> dict[str, dict[str, Any]]:
    """Read a complete category or fail; a partial scan is not an empty catalog."""
    expected_type = {"mod_asset": "module", "ai_employee": "employee"}[category]
    rows: dict[str, dict[str, Any]] = {}
    item_ids: set[int] = set()
    total = None
    for _ in range(100):
        query = urllib.parse.urlencode({
            "material_category": category, "limit": 100, "offset": len(rows)
        })
        page = read_json(f"{base}/api/market/catalog?{query}")
        if not isinstance(page, dict) or page.get("ok", True) is not True:
            raise ValueError("catalog request reported failure")
        reported, items = page.get("total"), page.get("items")
        if (
            type(reported) is not int
            or not 0 <= reported <= 10000
            or (total is not None and reported != total)
            or not isinstance(items, list)
            or len(items) > 100
            or len(rows) + len(items) > reported
        ):
            raise ValueError("invalid or changing catalog pagination")
        total = reported
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("invalid catalog product")
            pkg_id, item_id = item.get("pkg_id"), item.get("id")
            item_version = item.get("version")
            if (
                not isinstance(pkg_id, str) or not pkg_id.strip()
                or pkg_id != pkg_id.strip() or pkg_id in rows
                or type(item_id) is not int or item_id <= 0 or item_id in item_ids
                or not isinstance(item_version, str) or not item_version.strip()
                or item.get("material_category") != category
                or item.get("product_type") != expected_type
                or item.get("compliance_status") != "approved"
            ):
                raise ValueError("invalid, duplicate or misclassified catalog product")
            rows[pkg_id] = {
                "catalog_id": item_id, "market_version": item_version,
                "product_type": expected_type,
            }
            item_ids.add(item_id)
        if len(rows) == total:
            return rows
        if not items:
            raise ValueError("catalog ended before its reported total")
    raise ValueError("catalog pagination budget exhausted")


def reconcile_public_inventory(
    inventory: list[dict[str, str]], base: str, read_json: Callable[[str], dict[str, Any]]
) -> dict[str, Any]:
    """Produce a transient read-only receipt, never a second catalog or a publish matrix."""
    from scripts.dev.publish_modstore import PublishError

    parsed = urllib.parse.urlsplit(base)
    if (
        parsed.scheme != "https" or not parsed.hostname
        or parsed.username or parsed.password or parsed.path not in ("", "/")
        or parsed.query or parsed.fragment
    ):
        raise ValueError("catalog base must be an HTTPS origin")
    base = base.rstrip("/")
    catalog: dict[str, dict[str, Any]] = {}
    categories: dict[str, dict[str, Any]] = {}
    for category in ("mod_asset", "ai_employee"):
        try:
            found = read_public_category(base, category, read_json)
        except (PublishError, ValueError):
            categories[category] = {"state": "unknown"}
            continue
        if catalog.keys() & found.keys() or (
            {row["catalog_id"] for row in catalog.values()}
            & {row["catalog_id"] for row in found.values()}
        ):
            categories = {key: {"state": "unknown"} for key in ("mod_asset", "ai_employee")}
            catalog = {}
            break
        categories[category] = {"state": "read", "count": len(found)}
        catalog.update(found)
    complete = all(
        categories.get(key, {}).get("state") == "read"
        for key in ("mod_asset", "ai_employee")
    )
    rows = []
    for source in inventory:
        item = catalog.get(source["id"])
        expected_type = {"mod": "module", "employee_pack": "employee"}[source["artifact"]]
        if item is None:
            status = "not_visible" if complete else "unknown"
        elif item["product_type"] != expected_type:
            status = "category_mismatch"
        elif item["market_version"] != source["version"]:
            status = "different_version"
        else:
            status = "listed_exact" if complete else "observed_exact"
        rows.append({**source, **(item or {}), "status": status})
    return {"complete": complete, "categories": categories, "inventory": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--mod-id", default="")
    parser.add_argument("--base-sha", default="", help="Exact prior main SHA for push planning")
    parser.add_argument("--public-only", action="store_true")
    parser.add_argument("--plan-only", action="store_true", help="Discovery only; not release authorization")
    parser.add_argument("--inventory-only", action="store_true", help="Reconcile all public canonical sources with the existing public catalog; never publish")
    parser.add_argument("--catalog-base", default="", help="HTTPS origin for read-only inventory reconciliation")
    parser.add_argument("--wait-seconds", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    root = Path(run(Path.cwd(), "git", "rev-parse", "--show-toplevel"))
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repository):
        raise ValueError("invalid repository")
    if args.inventory_only:
        if (
            not args.plan_only or not args.public_only or not args.catalog_base
            or args.mod_id or args.base_sha
        ):
            raise ValueError("inventory-only requires public-only, plan-only and catalog-base; no mod-id or base-sha")
        from scripts.dev.publish_modstore import _request_json

        report = reconcile_public_inventory(
            public_inventory(root, args.source_sha),
            args.catalog_base,
            lambda url: _request_json(url, opener=urllib.request.urlopen, timeout=15),
        )
        receipt = {
            "source_sha": args.source_sha, "plan_only": True, "inventory_only": True,
            **report,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(receipt, indent=2) + "\n")
        print(json.dumps({
            "inventory_only": True, "complete": report["complete"],
            "source_count": len(report["inventory"]),
        }))
        return 0 if report["complete"] else 1
    if args.catalog_base:
        raise ValueError("catalog-base is only allowed for inventory-only")
    rows = discover(
        root,
        args.source_sha,
        args.mod_id,
        eligible=public_source_filter(root) if args.public_only else None,
        base_sha=args.base_sha,
    )
    if args.public_only and args.mod_id and not rows:
        raise ValueError("requested package has no eligible public canonical release")
    if args.plan_only:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            json.dumps({"source_sha": args.source_sha, "plan_only": True, "include": rows}, indent=2) + "\n"
        )
        print(json.dumps({"include": rows}, separators=(",", ":")))
        return 0
    if args.base_sha:
        raise ValueError("base_sha is only allowed for discovery without publication authorization")
    prefix = f"repos/{args.repository}"
    protection = json.loads(
        run(root, "gh", "api", f"{prefix}/branches/main/protection/required_status_checks")
    )
    deadline = time.monotonic() + min(max(args.wait_seconds, 0), 1800)
    while True:
        pages = json.loads(
            run(
                root,
                "gh",
                "api",
                "--paginate",
                "--slurp",
                f"{prefix}/commits/{args.source_sha}/check-runs?per_page=100",
            )
        )
        statuses = json.loads(
            run(
                root,
                "gh",
                "api",
                "--paginate",
                "--slurp",
                f"{prefix}/commits/{args.source_sha}/statuses?per_page=100",
            )
        )
        try:
            verify_required_checks(protection, pages, statuses, args.source_sha)
            break
        except ValueError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(min(30, max(0, deadline - time.monotonic())))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps({"source_sha": args.source_sha, "include": rows}, indent=2) + "\n"
    )
    print(json.dumps({"include": rows}, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
