from __future__ import annotations

"""Branch coverage for app/infrastructure/documents/shipment_resources.py."""

import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from app.infrastructure.documents.shipment_resources import (
    LegacyGeneratorLoadResult,
    load_legacy_shipment_document_generator,
)


class TestLegacyGeneratorLoadResult:
    def test_dataclass_frozen(self):
        r = LegacyGeneratorLoadResult(
            ShipmentDocumentGenerator=object,
            PurchaseUnitInfo=object,
            legacy_dir="/tmp/legacy",
        )
        assert r.legacy_dir == "/tmp/legacy"
        # frozen → mutations raise
        with pytest.raises((AttributeError, TypeError)):
            r.legacy_dir = "/other"


class TestLoadLegacyShipmentDocumentGenerator:
    def test_raises_import_error_when_no_dir(self, tmp_path):
        """No AI助手 directory anywhere → ImportError raised."""
        with (
            patch(
                "app.utils.path_io.path_utils.get_resource_path",
                return_value=str(tmp_path / "nonexistent"),
            ),
            patch("os.path.isdir", return_value=False),
            patch("os.path.exists", return_value=False),
        ):
            with pytest.raises(ImportError, match="shipment_document.py"):
                load_legacy_shipment_document_generator(caller_file=__file__)

    def test_raises_when_get_resource_path_fails(self, tmp_path):
        """get_resource_path raises → fallback dirs used, still no dir → ImportError."""
        with (
            patch(
                "app.utils.path_io.path_utils.get_resource_path",
                side_effect=FileNotFoundError("no resource"),
            ),
            patch("os.path.isdir", return_value=False),
            patch("os.path.exists", return_value=False),
        ):
            with pytest.raises(ImportError):
                load_legacy_shipment_document_generator(caller_file=__file__)

    def test_success_from_selected_file(self, tmp_path):
        """Happy path: directory found and the selected file is loaded."""
        legacy_dir = tmp_path / "AI助手"
        legacy_dir.mkdir()
        doc_py = legacy_dir / "shipment_document.py"
        doc_py.write_text("class ShipmentDocumentGenerator: pass\nclass PurchaseUnitInfo: pass\n")

        with (
            patch("app.utils.path_io.path_utils.get_resource_path", return_value=str(legacy_dir)),
            patch("os.path.isdir", side_effect=lambda p: str(p) == str(legacy_dir)),
            patch(
                "os.path.exists",
                side_effect=lambda p: str(p) == str(doc_py) or os.path.exists(p),
            ),
        ):
            result = load_legacy_shipment_document_generator(caller_file=__file__)

        assert result.legacy_dir == str(legacy_dir)
        assert result.ShipmentDocumentGenerator is not None
        assert result.PurchaseUnitInfo is not None

    @pytest.mark.parametrize(
        "cached", [None, SimpleNamespace(__file__="/wrong/shipment_document.py")]
    )
    def test_success_with_unrelated_cached_module(self, tmp_path, monkeypatch, cached):
        doc_py = tmp_path / "shipment_document.py"
        doc_py.write_text("class ShipmentDocumentGenerator: pass\nclass PurchaseUnitInfo: pass\n")
        monkeypatch.setattr(sys, "path", list(sys.path))
        monkeypatch.setitem(sys.modules, "shipment_document", cached)
        monkeypatch.setattr(
            "app.utils.path_io.path_utils.get_resource_path", lambda *args: str(tmp_path)
        )
        result = load_legacy_shipment_document_generator(caller_file=__file__)
        assert result.legacy_dir == str(tmp_path)
        assert result.ShipmentDocumentGenerator.__name__ == "ShipmentDocumentGenerator"
        assert result.PurchaseUnitInfo.__name__ == "PurchaseUnitInfo"

    def test_importlib_file_not_found(self, tmp_path):
        """importlib path raises ImportError when spec file doesn't exist."""
        legacy_dir = tmp_path / "AI助手"
        legacy_dir.mkdir()

        import builtins

        original_import = builtins.__import__

        def fail_import(name, *args, **kwargs):
            if name == "shipment_document":
                raise ImportError("not available")
            return original_import(name, *args, **kwargs)

        with (
            patch("app.utils.path_io.path_utils.get_resource_path", return_value=str(legacy_dir)),
            patch("os.path.isdir", side_effect=lambda p: str(p) == str(legacy_dir)),
            patch("os.path.exists", side_effect=lambda p: str(p).endswith("AI助手")),
            patch("builtins.__import__", side_effect=fail_import),
        ):
            with pytest.raises(ImportError):
                load_legacy_shipment_document_generator(caller_file=__file__)



def test_selected_file_does_not_execute_same_named_module(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    actual = tmp_path / "actual"
    decoy = tmp_path / "decoy"
    actual.mkdir()
    decoy.mkdir()
    (actual / "shipment_document.py").write_text(
        "from __future__ import annotations\n"
        "from dataclasses import dataclass\n"
        "@dataclass\nclass PurchaseUnitInfo:\n    name: str\n"
        "class ShipmentDocumentGenerator: pass\n",
        encoding="utf-8",
    )
    (decoy / "shipment_document.py").write_text(
        "raise RuntimeError('unrelated module executed')\n", encoding="utf-8"
    )
    monkeypatch.delitem(sys.modules, "shipment_document", raising=False)
    monkeypatch.setattr(sys, "path", [str(decoy), str(actual), *sys.path])
    monkeypatch.setattr(
        "app.utils.path_io.path_utils.get_resource_path", lambda *args: str(actual)
    )
    before = list(sys.path)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda _: load_legacy_shipment_document_generator(caller_file=__file__),
                range(40),
            )
        )
    first = results[0]
    assert first.PurchaseUnitInfo("customer").name == "customer"
    assert all(r.ShipmentDocumentGenerator is first.ShipmentDocumentGenerator for r in results)
    assert all(r.PurchaseUnitInfo is first.PurchaseUnitInfo for r in results)
    assert sys.path == before
    assert "shipment_document" not in sys.modules


def test_selected_files_are_isolated_and_failed_load_can_retry(tmp_path, monkeypatch):
    good = tmp_path / "good"
    bad = tmp_path / "bad"
    good.mkdir()
    bad.mkdir()
    source = "class ShipmentDocumentGenerator: pass\nclass PurchaseUnitInfo: pass\n"
    (good / "shipment_document.py").write_text(source, encoding="utf-8")
    (bad / "shipment_document.py").write_text(
        "class ShipmentDocumentGenerator: pass\n", encoding="utf-8"
    )
    monkeypatch.setattr(
        "app.utils.path_io.path_utils.get_resource_path", lambda *args: str(good)
    )
    first = load_legacy_shipment_document_generator(caller_file=__file__)
    monkeypatch.setattr(
        "app.utils.path_io.path_utils.get_resource_path", lambda *args: str(bad)
    )
    before = {name for name in sys.modules if name.startswith("_xcagi_shipment_document_")}
    with pytest.raises(ImportError, match="PurchaseUnitInfo"):
        load_legacy_shipment_document_generator(caller_file=__file__)
    assert {name for name in sys.modules if name.startswith("_xcagi_shipment_document_")} == before
    (bad / "shipment_document.py").write_text(source, encoding="utf-8")
    second = load_legacy_shipment_document_generator(caller_file=__file__)
    assert second.ShipmentDocumentGenerator is not first.ShipmentDocumentGenerator
    assert second.legacy_dir == str(bad)


def test_selected_file_is_not_added_to_global_import_path(tmp_path, monkeypatch):
    (tmp_path / "shipment_document.py").write_text(
        "class ShipmentDocumentGenerator: pass\nclass PurchaseUnitInfo: pass\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "path", [p for p in sys.path if p != str(tmp_path)])
    monkeypatch.setattr(
        "app.utils.path_io.path_utils.get_resource_path", lambda *args: str(tmp_path)
    )
    before = list(sys.path)
    result = load_legacy_shipment_document_generator(caller_file=__file__)
    assert result.legacy_dir == str(tmp_path)
    assert sys.path == before
