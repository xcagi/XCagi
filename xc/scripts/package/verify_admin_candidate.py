"""Bind the downloaded admin web bundle to the reloaded server's actual /admin mount."""

from __future__ import annotations

import argparse
import hashlib
import json
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit


class EntryAssets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.modules: set[str] = set()
        self.styles: set[str] = set()
        self.links: set[str] = set()

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "script" and fields.get("type") == "module" and fields.get("src"):
            self.modules.add(fields["src"])
        elif tag == "link" and fields.get("href"):
            rel = set((fields.get("rel") or "").split())
            if "stylesheet" in rel:
                self.styles.add(fields["href"])
            if rel & {"icon", "preload", "modulepreload"}:
                self.links.add(fields["href"])


def tree_digest(root: Path) -> str:
    if not (root / "index.html").is_file() or not (root / "index.html").stat().st_size:
        raise ValueError("Missing or empty admin index")
    result = hashlib.sha256()
    for artifact in sorted(root.rglob("*")):
        if artifact.is_symlink():
            raise ValueError("Unexpected symlink in admin archive")
        if artifact.is_file():
            name = artifact.relative_to(root).as_posix().encode("utf-8")
            with artifact.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").digest()
            result.update(name + b"\0" + digest)
    return result.hexdigest()


def verify_routes(root: Path, expected_digest: str) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app.fastapi_app.static_mounts import mount_admin_console_static

    if tree_digest(root) != expected_digest:
        raise ValueError("Container admin files differ from the downloaded archive")
    app = FastAPI()
    mount_admin_console_static(app)
    entry = (root / "index.html").read_bytes()
    assets = EntryAssets()
    assets.feed(entry.decode("utf-8"))
    if not assets.modules or not assets.styles:
        raise ValueError("Admin index lacks its Vite module or stylesheet")
    urls = assets.modules | assets.styles | assets.links
    with TestClient(app, base_url="http://admin-candidate.invalid") as client:
        for url in ("/admin/", "/admin/login"):
            response = client.get(url, follow_redirects=False)
            if response.status_code != 200 or response.content != entry:
                raise ValueError(f"Admin entry differs at {url}")
        for url in sorted(urls):
            parts = urlsplit(url)
            path = unquote(parts.path)
            if parts.scheme or parts.netloc or not path.startswith("/admin/"):
                raise ValueError(f"Admin asset is outside its same-origin mount: {url}")
            relative = Path(path.removeprefix("/admin/"))
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError(f"Invalid admin asset path: {url}")
            data = (root / relative).read_bytes()
            response = client.get(url, follow_redirects=False)
            if not data or response.status_code != 200 or response.content != data:
                raise ValueError(f"Admin asset differs at {url}")
    print(json.dumps({"tree_sha256": expected_digest, "verified_entry_assets": len(urls)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--verify-mounted", metavar="TREE_SHA256")
    options = parser.parse_args()
    if options.verify_mounted is None:
        print(tree_digest(options.directory))
    else:
        verify_routes(options.directory, options.verify_mounted)
