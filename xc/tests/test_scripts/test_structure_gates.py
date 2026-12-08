"""First-party structure counts respect Git ownership and independent package boundaries."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "check_structure_gates.py"
SPEC = importlib.util.spec_from_file_location("structure_gates", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
gates = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gates)


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
    )


def test_initialized_submodule_does_not_change_first_party_gates(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "host"
    child = tmp_path / "child"
    repo.mkdir()
    child.mkdir()
    git(repo, "init", "-q")
    git(child, "init", "-q")
    for name in ("giant.py", "ports.py", "blueprints.py"):
        (child / name).write_text("#" + "x" * 100_001, encoding="utf-8")
    git(child, "add", ".")
    git(
        child,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "fixture",
    )

    (repo / "xc/app/fastapi_routes").mkdir(parents=True)
    # A similarly named ordinary directory remains host-owned and must still count.
    ordinary = repo / "external/ordinary"
    ordinary.mkdir(parents=True)
    (ordinary / "giant.py").write_text("#" + "x" * 100_001, encoding="utf-8")
    (repo / ".gitignore").write_text("build/\n", encoding="utf-8")
    build = repo / "xc/build/lib/app"
    build.mkdir(parents=True)
    (build / "ports.py").write_text("#" + "x" * 100_001, encoding="utf-8")
    submodule = "external/独立 child"
    git(
        repo,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "add",
        "-q",
        str(child),
        submodule,
    )

    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--repo", str(repo), "--fail-on-warn"])
    initialized_status = gates.main()
    initialized = capsys.readouterr()
    assert "py>40KB=1 testish=0" in initialized.out
    assert "py>100KB nontest=1" in initialized.out
    assert "ports_repo_wide=0" in initialized.out
    assert "blueprints.py=0" in initialized.out

    git(repo, "submodule", "deinit", "--force", "--", submodule)
    assert not (repo / submodule / "giant.py").exists()
    assert gates.main() == initialized_status
    assert capsys.readouterr() == initialized

    git(
        repo,
        "-c",
        "protocol.file.allow=always",
        "submodule",
        "update",
        "--init",
        "--",
        submodule,
    )
    assert (repo / submodule / "giant.py").exists()
    assert gates.main() == initialized_status
    assert capsys.readouterr() == initialized


def test_missing_git_ownership_fails_instead_of_reporting_partial_counts(
    tmp_path, monkeypatch, capsys
):
    (tmp_path / "xc/app").mkdir(parents=True)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--repo", str(tmp_path)])
    assert gates.main() == 3
    result = capsys.readouterr()
    assert "cannot read Git index ownership" in result.err
    assert "py>40KB" not in result.out


def _write_blueprint(repo: Path, package_dir: str, manifest: str | None) -> Path:
    root = repo / package_dir
    path = root / "backend" / "blueprints.py"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# fixture\n", encoding="utf-8")
    if manifest is not None:
        (root / "manifest.json").write_text(manifest, encoding="utf-8")
    return path


def test_declared_package_blueprints_are_independent_of_host_ratchet(tmp_path, monkeypatch, capsys):
    git(tmp_path, "init", "-q")
    (tmp_path / "xc/app/fastapi_routes").mkdir(parents=True)
    for i in range(45):
        manifest = json.dumps(
            {"id": f"system-{i}", "version": "1.0.0", "backend": {"entry": "blueprints"}}
        )
        _write_blueprint(tmp_path, f"xc/mods/system-{i}", manifest)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--repo", str(tmp_path)])
    gates.main()
    output = capsys.readouterr().out
    assert "blueprints.py=0 (non-package baseline 40); declared_package_blueprints=45" in output
    assert "G12: non-package blueprints.py" not in output

    # The original cap still blocks actual non-package growth.
    for i in range(41):
        _write_blueprint(tmp_path, f"external/host-{i}", None)
    assert gates.main() == 1
    output = capsys.readouterr().out
    assert "blueprints.py=41 (non-package baseline 40); declared_package_blueprints=45" in output
    assert "G12: non-package blueprints.py 41 > baseline 40" in output


def test_blueprint_scope_requires_canonical_package_root_and_explicit_manifest(tmp_path):
    valid = json.dumps({"id": "example", "version": "1.0", "backend": {"entry": "blueprints"}})
    roots = (
        "xc/mods/example",
        "xc/mods/industry/example",
        "xc/mods_admin/_employees/example",
        "成都修茈科技有限公司/MODstore_deploy/library/example",
        "成都修茈科技有限公司/MODstore_deploy/examples/example",
        "成都修茈科技有限公司/MODstore_deploy/templates/skeleton",
    )
    packages = [_write_blueprint(tmp_path, root, valid) for root in roots]
    packages.append(
        _write_blueprint(tmp_path, "xc/mods/explicit-suffix", valid.replace('"blueprints"', '"blueprints.py"'))
    )
    non_packages = [
        _write_blueprint(tmp_path, "xc/app/example", valid),
        _write_blueprint(tmp_path, "xc/mods", valid),
        _write_blueprint(tmp_path, "xc/mods/missing", None),
        _write_blueprint(tmp_path, "xc/mods/invalid", "{"),
        _write_blueprint(tmp_path, "xc/mods/list", "[]"),
        _write_blueprint(tmp_path, "xc/mods/other-entry", valid.replace('"blueprints"', '"other"')),
        _write_blueprint(tmp_path, "xc/mods/no-version", '{"id":"example","backend":{"entry":"blueprints"}}'),
        _write_blueprint(tmp_path, "xc/mods/bad-backend", '{"id":"example","version":"1","backend":[]}'),
    ]
    root_blueprint = tmp_path / "blueprints.py"
    root_blueprint.touch()
    non_packages.append(root_blueprint)
    assert gates.split_blueprint_sources(tmp_path, packages + non_packages) == (non_packages, packages)
