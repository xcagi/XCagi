"""Formal management archives own their private skill contracts and implementations."""

import hashlib
import json
import zipfile
from pathlib import Path

from scripts.build_mod import build_xcemp


def test_market_and_formal_employee_archives_are_separate(tmp_path):
    host = Path(__file__).resolve().parents[2]
    roster = json.loads((host / "config" / "duty_roster.json").read_text())
    owners = roster["management_skill_owners"]
    formal = {employee for area in roster["areas"].values() for employee in area["ids"]}
    from scripts.dev.mods_ssot import SOURCE_ONLY_MODS

    assert {f"store-{skill}" for skill in owners} <= SOURCE_ONLY_MODS
    assert len(formal) == 12 and len(owners) == 43
    bundled = {}
    for employee in formal:
        root = next(host.glob(f"mods*/_employees/{employee}/manifest.json")).parent
        artifact, _ = build_xcemp(root, tmp_path)
        with zipfile.ZipFile(artifact) as archive:
            for member in archive.namelist():
                if not member.startswith("management_skills/") or not member.endswith(
                    "/contract.json"
                ):
                    continue
                _, skill, _ = member.split("/")
                contract = json.loads(archive.read(member))
                assert contract["id"] == owners[skill] == employee and skill not in bundled
                code = archive.read(
                    f"management_skills/{skill}/backend/employees/{contract['module']}.py"
                )
                assert hashlib.sha256(code).hexdigest() == contract["module_sha256"]
                bundled[skill] = code
    assert bundled.keys() == owners.keys()
    for skill, code in bundled.items():
        market = host / "mods" / "employees" / ("store-" + skill)
        artifact, _ = build_xcemp(market, tmp_path)
        with zipfile.ZipFile(artifact) as archive:
            manifest = json.loads(archive.read("manifest.json"))
            assert manifest["id"] == market.name and not manifest["public_listing"]
            assert not manifest.get("triggers") and not manifest["employee_config_v2"]["tools"]
            assert not any(path.startswith("management_skills/") for path in archive.namelist())
            assert any(
                archive.read(name) == code for name in archive.namelist() if name.endswith(".py")
            )
