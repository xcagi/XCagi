"""Package public planning metadata from the host revision used to build the API."""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from modstore_server.solution_capabilities import _source_manifests


def package_advisor_source(host: Path, destination: Path) -> None:
    if not (host / "mods").is_dir():
        raise FileNotFoundError(host / "mods")
    config = destination / "config"
    config.mkdir(parents=True)
    for filename in ("industry_baseline.json", "industry_presets.json"):
        shutil.copyfile(host / "config" / filename, config / filename)

    mods = destination / "mods"
    mods.mkdir()
    for package_id, manifest in _source_manifests(host).items():
        target = mods / package_id
        target.mkdir()
        (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    package_advisor_source(Path(sys.argv[1]), Path(sys.argv[2]))
