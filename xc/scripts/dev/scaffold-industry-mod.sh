#!/usr/bin/env bash
# 从现有行业模板生成已通过 schema 校验的编辑源。
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
if (( $# < 2 || $# > 3 )); then
  echo "用法: $0 <行业编号> <mod-id> [行业显示名]" >&2
  exit 1
fi

python3 - "$@" <<'PY'
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

from app.infrastructure.contracts.industry_package_validator import validate_industry_manifest

industry_id, mod_id, *names = sys.argv[1:]
name = names[0] if names else f"{industry_id}行业"
if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*-industry", mod_id):
    raise SystemExit("mod-id 须使用小写字母、数字及连字符，并以 -industry 结尾")
mods = Path("mods")
layer = mods / "industry"
target = layer / mod_id
if target.exists() or (mods / mod_id).exists():
    raise SystemExit(f"已存在同名 Mod：{mod_id}")
template_name = os.environ.get("SCAFFOLD_TEMPLATE_MOD") or "coating-industry"
if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", template_name):
    raise SystemExit("模板名称无效")
template = layer / template_name
if not template.is_dir():
    template = mods / template_name
if not (template / "manifest.json").is_file():
    raise SystemExit(f"找不到模板：{template_name}")
layer.mkdir(exist_ok=True)
with tempfile.TemporaryDirectory(dir=layer, prefix=".scaffold-") as work:
    staged = Path(work) / mod_id
    shutil.copytree(template, staged, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    manifest = staged / "manifest.json"
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data.update(
        id=mod_id, name=f"{name}包", description=f"{name}行业包",
        version="1.0.0",
        legacy_mod_ids=[], import_templates=[], samples=[],
        onboarding={"custom_line_hint": f"{name}定制菜单与 AI 员工", "custom_mod_ids": []},
        migrations={"schema_version": 1, "scripts_dir": "migrations"},
    )
    data["industry"].update(id=industry_id, name=name, description=f"{name}业务配置")
    data["frontend"]["pro_entry_path"] = "/" + mod_id
    manifest.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for rel in ("data/import_templates", "data/samples", "migrations"):
        directory = staged / rel
        directory.mkdir(parents=True, exist_ok=True)
        (directory / ".gitkeep").touch()
    errors = validate_industry_manifest(manifest, require_baseline=False)
    if errors:
        raise SystemExit("\n".join(errors))
    staged.rename(target)
print(f"已生成 {target}。请调整行业字段，在 config/industry_baseline.json 登记该包，再运行 python scripts/dev/mods_ssot.py sync。")
PY
