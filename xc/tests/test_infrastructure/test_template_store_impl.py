"""测试 template_store_impl 模块的文件系统模板库。"""

import json
import os
from unittest.mock import MagicMock, patch

import pytest

from app.infrastructure.templates.template_store_impl import FileSystemTemplateStore


@pytest.fixture
def store(tmp_path):
    return FileSystemTemplateStore(str(tmp_path))


@pytest.fixture
def store_with_files(tmp_path):
    (tmp_path / "发货单模板.xlsx").write_bytes(b"PK fake xlsx")
    (tmp_path / "产品清单.xlsx").write_bytes(b"PK fake xlsx2")
    templates_dir = tmp_path / "templates"
    templates_dir.mkdir()
    (templates_dir / "合同模板.docx").write_bytes(b"PK fake docx")
    return FileSystemTemplateStore(str(tmp_path))


class TestInit:
    def test_creates_template_dir(self, tmp_path):
        store = FileSystemTemplateStore(str(tmp_path))
        assert os.path.isdir(os.path.join(str(tmp_path), "templates"))


class TestInferTemplateType:
    @pytest.mark.parametrize(
        "filename,expected",
        [
            ("客户列表.xlsx", "客户"),
            ("原材料清单.xlsx", "原材料"),
            ("产品价格表.xlsx", "产品"),
            ("出货记录.xlsx", "出货记录"),
            ("发货单模板.xlsx", "发货单"),
            ("其他文件.xlsx", "Excel"),
            ("", "Excel"),
        ],
    )
    def test_type(self, store, filename, expected):
        assert store._infer_template_type_from_filename(filename) == expected


class TestMapCategory:
    @pytest.mark.parametrize(
        "kind,expected",
        [
            ("标签模板", "label_print"),
            ("label", "label_print"),
            ("打印模板", "label_print"),
            ("发货单", "excel"),
            (None, "excel"),
            ("", "excel"),
        ],
    )
    def test_category(self, kind, expected):
        assert FileSystemTemplateStore._map_category(kind) == expected


class TestLegacyTemplates:
    def test_no_files(self, store):
        templates = store._legacy_templates()
        assert len(templates) == 2
        assert all(not t["exists"] for t in templates)

    def test_with_shipment_template(self, tmp_path):
        (tmp_path / "发货单模板.xlsx").write_bytes(b"PK")
        store = FileSystemTemplateStore(str(tmp_path))
        templates = store._legacy_templates()
        shipment = next(t for t in templates if t["id"] == "shipment")
        assert shipment["exists"] is True
        fallback = next(t for t in templates if t["id"] == "fallback")
        assert fallback["exists"] is False


class TestDiscoverExcelTemplates:
    def test_no_files(self, store):
        templates = store._discover_excel_templates()
        assert templates == []

    def test_discovers_xlsx(self, store_with_files):
        templates = store_with_files._discover_excel_templates()
        filenames = [t["filename"] for t in templates]
        assert "发货单模板.xlsx" in filenames
        assert "产品清单.xlsx" in filenames

    def test_skips_temp_files(self, tmp_path):
        (tmp_path / "~$temp.xlsx").write_bytes(b"temp")
        store = FileSystemTemplateStore(str(tmp_path))
        templates = store._discover_excel_templates()
        assert len(templates) == 0

    def test_skips_non_excel(self, tmp_path):
        (tmp_path / "readme.txt").write_text("not excel")
        store = FileSystemTemplateStore(str(tmp_path))
        templates = store._discover_excel_templates()
        assert len(templates) == 0

    def test_dedup_by_path(self, tmp_path):
        (tmp_path / "test.xlsx").write_bytes(b"PK")
        templates_dir = tmp_path / "templates"
        templates_dir.mkdir()
        (templates_dir / "test.xlsx").write_bytes(b"PK2")
        store = FileSystemTemplateStore(str(tmp_path))
        templates = store._discover_excel_templates()
        filenames = [t["filename"] for t in templates]
        assert filenames.count("test.xlsx") == 2


class TestDiscoverWordTemplates:
    def test_no_files(self, store):
        templates = store._discover_word_templates()
        assert templates == []

    def test_discovers_docx(self, store_with_files):
        templates = store_with_files._discover_word_templates()
        filenames = [t["filename"] for t in templates]
        assert "合同模板.docx" in filenames

    def test_price_list_rename(self, tmp_path):
        (tmp_path / "price_list_default.docx").write_bytes(b"PK")
        store = FileSystemTemplateStore(str(tmp_path))
        templates = store._discover_word_templates()
        if templates:
            assert templates[0]["name"] == "产品价格表（Word 价目）"

    def test_skips_temp_files(self, tmp_path):
        (tmp_path / "~$temp.docx").write_bytes(b"temp")
        store = FileSystemTemplateStore(str(tmp_path))
        templates = store._discover_word_templates()
        assert len(templates) == 0


class TestListTemplates:
    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_empty_store(self, mock_db, store):
        templates = store.list_templates()
        assert templates == []

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_with_excel_files(self, mock_db, store_with_files):
        templates = store_with_files.list_templates()
        filenames = [t["filename"] for t in templates]
        assert "发货单模板.xlsx" in filenames

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_deduplication(self, mock_db, store_with_files):
        templates = store_with_files.list_templates()
        paths = [t.get("path") for t in templates if t.get("path")]
        assert len(paths) == len(set(paths))


class TestListByType:
    @pytest.mark.parametrize(
        "kind,active_only,expected",
        [
            ("不存在", True, []),
            ("发货单", True, ["db:2"]),
            ("发货单", False, ["db:1", "db:2"]),
        ],
    )
    def test_filter(self, store, kind, active_only, expected):
        rows = [
            {"id": "db:1", "template_type": "发货单", "is_active": 0, "name": "旧模板"},
            {"id": "db:2", "template_type": "发货单", "is_active": 1, "name": "新模板"},
        ]
        with patch.object(store, "_db_templates", return_value=rows):
            assert [t["id"] for t in store.list_by_type(kind, active_only)] == expected


class TestGetDefaultForType:
    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_no_templates(self, mock_db, store):
        result = store.get_default_for_type("发货单")
        assert result is None

    @patch.object(
        FileSystemTemplateStore,
        "_db_templates",
        return_value=[
            {"id": "db:1", "template_type": "发货单", "is_active": 1, "path": None, "db_id": 1},
        ],
    )
    def test_db_template_no_path(self, mock_db, store):
        result = store.get_default_for_type("发货单")
        assert result is None

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_fallback_to_legacy_shipment(self, mock_db, tmp_path):
        (tmp_path / "发货单模板.xlsx").write_bytes(b"PK")
        store = FileSystemTemplateStore(str(tmp_path))
        result = store.get_default_for_type("发货单")
        assert result is not None
        assert result["id"] == "shipment"


class TestResolveTemplateFile:
    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_legacy_shipment(self, mock_db, tmp_path):
        (tmp_path / "发货单模板.xlsx").write_bytes(b"PK")
        store = FileSystemTemplateStore(str(tmp_path))
        result = store.resolve_template_file("shipment")
        assert result is not None
        assert "发货单模板.xlsx" in result

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_unknown_id_returns_none(self, mock_db, store):
        result = store.resolve_template_file("nonexistent")
        assert result is None

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_fs_prefix(self, mock_db, tmp_path):
        (tmp_path / "test.xlsx").write_bytes(b"PK")
        store = FileSystemTemplateStore(str(tmp_path))
        result = store.resolve_template_file("fs:test.xlsx")
        assert result is not None
        assert "test.xlsx" in result

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_fs_prefix_not_found(self, mock_db, store):
        result = store.resolve_template_file("fs:nonexistent.xlsx")
        assert result is None


class TestSaveTemplateFile:
    @pytest.mark.filterwarnings("error:The default datetime adapter is deprecated:DeprecationWarning")
    def test_tenant_save_updates_the_sqlite_catalog(self, tmp_path, monkeypatch):
        import sqlite3
        from contextlib import closing

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from app.db import session as db_session
        from app.db.init_db import init_template_tables
        from app.infrastructure.tenant_scope import tenant_scope

        database = tmp_path / "templates.sqlite"
        url = f"sqlite:///{database}"
        monkeypatch.setenv("DATABASE_URL", url)
        monkeypatch.setenv("XCAGI_DESKTOP_MODE", "0")
        init_template_tables(str(database))
        engine = create_engine(url)
        monkeypatch.setattr(db_session, "SessionLocal", sessionmaker(bind=engine))
        try:
            with closing(sqlite3.connect(database)) as db:
                db.executemany(
                    "INSERT INTO templates(template_name, template_type, tenant_id, updated_at) "
                    "VALUES (?, '发货单', ?, '2001-01-01 00:00:00')",
                    [("previous", 31), ("neighbor", 32)],
                )
                db.commit()
            source = tmp_path / "source.xlsx"
            source.write_bytes(b"template bytes")
            with tenant_scope(31):
                result = FileSystemTemplateStore(str(tmp_path)).save_template_file(
                    source.name, "target.xlsx", True
                )
            assert result["saved"] is True
            assert (tmp_path / "target.xlsx").read_bytes() == source.read_bytes()
            with closing(sqlite3.connect(database)) as db:
                rows = db.execute(
                    "SELECT tenant_id, template_name, is_active, updated_at "
                    "FROM templates ORDER BY id"
                ).fetchall()
            assert [row[:3] for row in rows] == [
                (31, "previous", 0),
                (32, "neighbor", 1),
                (31, "发货单模板", 1),
            ]
            assert rows[0][3] > "2001-01-01 00:00:00"
            assert rows[1][3] == "2001-01-01 00:00:00"
        finally:
            engine.dispose()

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_source_not_found(self, mock_db, store):
        result = store.save_template_file("nonexistent.xlsx", "target.xlsx", True)
        assert result["success"] is False

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_save_with_overwrite(self, mock_db, tmp_path):
        source = tmp_path / "source.xlsx"
        source.write_bytes(b"PK source")
        store = FileSystemTemplateStore(str(tmp_path))
        result = store.save_template_file("source.xlsx", "target.xlsx", True)
        assert result["success"] is True
        assert result["saved"] is True

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_save_without_overwrite_existing(self, mock_db, tmp_path):
        source = tmp_path / "source.xlsx"
        source.write_bytes(b"PK source")
        target = tmp_path / "target.xlsx"
        target.write_bytes(b"PK existing")
        store = FileSystemTemplateStore(str(tmp_path))
        result = store.save_template_file("source.xlsx", "target.xlsx", False)
        assert result["success"] is True
        assert result["saved"] is False

    @patch.object(FileSystemTemplateStore, "_db_templates", return_value=[])
    def test_default_names(self, mock_db, tmp_path):
        source = tmp_path / "尹玉华132.xlsx"
        source.write_bytes(b"PK source")
        store = FileSystemTemplateStore(str(tmp_path))
        result = store.save_template_file("", "", True)
        assert result["success"] is True


class TestSaveTemplate:
    def test_empty_name_fails(self, store):
        result = store.save_template({"template_name": ""})
        assert result["success"] is False
        assert "不能为空" in result["message"]

    def test_empty_name_whitespace(self, store):
        result = store.save_template({"template_name": "   "})
        assert result["success"] is False

    @patch("app.db.session.get_db")
    def test_save_success(self, mock_get_db, store):
        mock_db = MagicMock()
        mock_result = MagicMock()
        mock_result.lastrowid = 42
        mock_db.execute.return_value = mock_result
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = mock_db

        result = store.save_template({"template_name": "测试模板"})
        assert result["success"] is True
        assert result["id"] == 42

    @patch("app.db.session.get_db")
    def test_save_with_all_fields(self, mock_get_db, store):
        mock_db = MagicMock()
        mock_result = MagicMock()
        mock_result.lastrowid = 99
        mock_db.execute.return_value = mock_result
        mock_db.__enter__ = MagicMock(return_value=mock_db)
        mock_db.__exit__ = MagicMock(return_value=False)
        mock_get_db.return_value = mock_db

        result = store.save_template(
            {
                "template_name": "完整模板",
                "template_type": "发货单",
                "template_key": "tpl_full",
                "original_file_path": "/tmp/test.xlsx",
                "analyzed_data": {"key": "value"},
                "editable_config": {"editable": True},
                "zone_config": {"zones": []},
                "merged_cells_config": {},
                "style_config": None,
                "business_rules": {"rule": 1},
            }
        )
        assert result["success"] is True


def test_list_does_not_rediscover_deleted_database_files(store, tmp_path, monkeypatch):
    path = tmp_path / "deleted-customer-template.xlsx"
    path.write_bytes(b"synthetic template bytes")
    monkeypatch.setattr(store, "_db_templates", lambda: [])
    monkeypatch.setattr(store, "_legacy_templates", lambda: [])
    monkeypatch.setattr(store, "_without_hidden_paths", lambda rows: rows)
    assert store.list_templates() == []
    assert path.exists(), "listing must not delete the retained source file"
