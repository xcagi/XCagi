"""Load a package's declared entry through the host's production importer."""
from pathlib import Path

from app.infrastructure.mods.manifest import parse_manifest
from app.infrastructure.mods.mod_manager import import_mod_backend_py


def installed_entry(directory: Path, mod_id: str):
    metadata = parse_manifest(str(directory))
    assert metadata and metadata.id == mod_id
    return import_mod_backend_py(str(directory), mod_id, metadata.backend_entry)
