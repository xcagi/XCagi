import json

from scripts.dev import verify_employee_contract as contracts


def test_employee_mirror_requires_an_explicit_package_and_preserves_contract_checks(
    tmp_path, monkeypatch
):
    employee = tmp_path / "host" / "mods/_employees/alpha"
    employee.mkdir(parents=True)
    config = {
        "identity": {"area": "ops"},
        "workspace_policy": {"scope_globs": ["yuangon/ops/alpha/**"]},
        "collaboration": {"depends_on": ["beta"]},
        "actions": {"handlers": ["run"]},
    }
    manifest = {"id": "alpha", "depends_on": ["beta"], "employee_config_v2": config}
    (employee / "manifest.json").write_text(json.dumps(manifest))
    worker = employee / "backend/employees/alpha.py"
    worker.parent.mkdir(parents=True)
    worker.write_text("_DISPATCH = {'run': run}\n")
    monkeypatch.delenv("MODSTORE_YUANGON_ROOT", raising=False)
    assert contracts.check_employee(employee)[1] == [
        (contracts.ERROR, "set MODSTORE_YUANGON_ROOT to the employee definitions package")
    ]
    store = tmp_path / "standalone"
    monkeypatch.setenv("MODSTORE_YUANGON_ROOT", str(store))
    assert contracts.check_employee(employee)[1] == [
        (contracts.ERROR, "yuangon/ops/alpha/employee.yaml missing")
    ]
    definition = store / "ops/alpha/employee.yaml"
    definition.parent.mkdir(parents=True)
    definition.write_text("depends_on: [beta]\nactions: {handlers: [run]}\n")
    assert contracts.check_employee(employee) == ("alpha", [])
    definition.write_text("depends_on: [other]\nactions: {handlers: [stop]}\n")
    issues = contracts.check_employee(employee)[1]
    assert len(issues) == 2 and all(level == contracts.WARN for level, _ in issues)
    assert "depends_on" in issues[0][1] and "handlers" in issues[1][1]
    monkeypatch.delenv("MODSTORE_YUANGON_ROOT")
    config["identity"] = {}
    (employee / "manifest.json").write_text(json.dumps(manifest))
    assert contracts.check_employee(employee) == ("alpha", [])
