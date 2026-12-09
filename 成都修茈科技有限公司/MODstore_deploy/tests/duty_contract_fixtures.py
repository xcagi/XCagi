"""Locate owned implementation sources for pure fixture tests, never runtime admission."""

from __future__ import annotations

import hashlib
import json
import sys
from dataclasses import dataclass
from pathlib import Path

from modstore_server.duty_roster import MANAGEMENT_SKILL_OWNERS
from modstore_server.duty_workforce_contracts import (
    resolve_reviewed_duty_employee_root,
    workforce_contract_map,
)

HOST_SOURCE = Path(__file__).resolve().parents[3] / "xc"


@dataclass(frozen=True)
class DutyFixtureSource:
    owner_id: str
    skill_id: str
    root: Path
    manifest: dict

    def module_path(self, module_name: str) -> Path:
        assert module_name.isidentifier()
        relative = Path("backend", "employees", module_name + ".py")
        if self.skill_id:
            assert self.manifest["module"] == module_name
            implementation = self.root / "management_skills" / self.skill_id
            if not (implementation / relative).is_file():
                host = HOST_SOURCE
                assert self.root in {
                    host / layer / "_employees" / self.owner_id for layer in ("mods_admin", "mods")
                }
                implementation = host / "mods" / "employees" / ("store-" + self.skill_id)
            path = implementation / relative
            assert path.resolve() == path and path.is_file()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == self.manifest["module_sha256"]
        else:
            direct = self.manifest["employee_config_v2"]["actions"]["direct_python"]
            assert direct["module"] == module_name
            path = self.root / relative
            assert path.resolve() == path and path.is_file()
        # The owned modules use the host SDK; source-only tests must load that same
        # checkout even when the standalone store environment has no editable host install.
        if str(HOST_SOURCE) not in sys.path:
            sys.path.insert(0, str(HOST_SOURCE))
        return path

    def work_contract(self) -> dict:
        owner = workforce_contract_map()[self.owner_id]
        return owner["skills"][self.skill_id] if self.skill_id else owner


def duty_fixture_source(employee_id: str) -> DutyFixtureSource:
    owner_id = MANAGEMENT_SKILL_OWNERS.get(employee_id, employee_id)
    skill_id = employee_id if owner_id != employee_id else ""
    root = resolve_reviewed_duty_employee_root(owner_id)
    path = (
        root / "management_skills" / skill_id / "contract.json"
        if skill_id
        else root / "manifest.json"
    )
    assert path.resolve() == path and path.is_file()
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert manifest["id"] == owner_id
    return DutyFixtureSource(owner_id, skill_id, root, manifest)
