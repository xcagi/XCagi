"""将 json-report-employee 发布到 catalog 并设为 AI 市场公开展示。"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

PKG_ID = "json-report-employee"
META = {
    "name": "JSON 量化报告员",
    "description": (
        "上传 document_full.json（Word 全量读取产出或 execute_result），"
        "生成带样式的 HTML 量化分析报告。"
    ),
    "industry": "文档/知识",
}


def main() -> int:
    from modstore_server.catalog_store import (
        append_package,
        package_manifest_alignment_errors,
    )
    from modstore_server.catalog_sync import upsert_catalog_item_from_xc_package_dict
    from modstore_server.employee_asset_pipeline import (
        build_employee_pack_zip_for_library,
    )
    from modstore_server.mod_scaffold_runner import modstore_library_path
    from modstore_server.models import CatalogItem, User, get_session_factory, init_db

    init_db()
    sf = get_session_factory()
    lib = modstore_library_path()
    pack_dir = lib / PKG_ID
    mf_path = pack_dir / "manifest.json"
    if not mf_path.is_file():
        print(
            json.dumps(
                {"ok": False, "pkg_id": PKG_ID, "error": "manifest_missing"},
                ensure_ascii=False,
            )
        )
        return 1

    raw_mf = json.loads(mf_path.read_text(encoding="utf-8"))
    zip_bytes = build_employee_pack_zip_for_library(PKG_ID, raw_mf, pack_dir=pack_dir)
    rec = {
        "id": PKG_ID,
        "name": META["name"],
        "version": str(raw_mf.get("version") or "1.0.0"),
        "description": META["description"],
        "artifact": "employee_pack",
        "industry": META["industry"],
        "release_channel": "stable",
        "commerce": {"mode": "free", "price": 0},
        "license": {"type": "personal", "verify_url": None},
    }

    with sf() as db:
        admin = db.query(User).filter(User.username == "admin").first()
        if not admin:
            admin = db.query(User).order_by(User.id.asc()).first()
        if not admin:
            print(json.dumps({"ok": False, "error": "no user in db"}, ensure_ascii=False))
            return 2
        author_id = int(admin.id)

        with tempfile.NamedTemporaryFile(suffix=".xcemp", delete=False) as tmp:
            tmp.write(zip_bytes)
            tmp_path = Path(tmp.name)
        try:
            align_errs = package_manifest_alignment_errors(rec, tmp_path)
            if align_errs:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "pkg_id": PKG_ID,
                            "error": "manifest_alignment_failed",
                            "error_count": len(align_errs),
                        },
                        ensure_ascii=False,
                    )
                )
                return 1
            saved = append_package(rec, tmp_path)
        finally:
            tmp_path.unlink(missing_ok=True)

        upsert_catalog_item_from_xc_package_dict(db, saved, author_id=author_id)
        row = db.query(CatalogItem).filter(CatalogItem.pkg_id == PKG_ID).first()
        if not row:
            row = CatalogItem(pkg_id=PKG_ID, author_id=author_id)
            db.add(row)
        row.version = saved.get("version") or rec["version"]
        row.name = saved.get("name") or rec["name"]
        row.description = saved.get("description") or rec["description"]
        row.price = 0.0
        row.artifact = "employee_pack"
        row.industry = saved.get("industry") or rec["industry"]
        row.stored_filename = saved.get("stored_filename") or ""
        row.sha256 = saved.get("sha256") or ""
        row.is_public = True
        row.compliance_status = "approved"
        row.material_category = "ai_employee"
        db.commit()
        from modstore_server.market_catalog_api import _invalidate_market_catalog_caches

        _invalidate_market_catalog_caches()
        print(
            json.dumps(
                {
                    "ok": True,
                    "pkg_id": PKG_ID,
                    "catalog_item_id": row.id,
                },
                ensure_ascii=False,
            )
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
