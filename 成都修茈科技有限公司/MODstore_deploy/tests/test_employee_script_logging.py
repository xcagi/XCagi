"""CLI diagnostics omit private results; publishing is replaced by local test doubles."""

from __future__ import annotations

import copy
import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PRIVATE = "synthetic-confidential-fixture-content"


def _module(monkeypatch, name, **attributes):
    module = ModuleType(name)
    module.__dict__.update(attributes)
    monkeypatch.setitem(sys.modules, name, module)
    return module


def _load_script(monkeypatch, name):
    # Importing the chart publisher must not load any developer deployment environment.
    _module(monkeypatch, "dotenv", load_dotenv=Mock())
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec = importlib.util.spec_from_file_location(f"logging_test_{name}", SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _output(capsys):
    captured = capsys.readouterr()
    assert PRIVATE not in captured.out + captured.err
    assert not captured.err
    return json.loads(captured.out)


@pytest.mark.parametrize("ok", [False, True])
@pytest.mark.parametrize("context_chars", [17, PRIVATE])
def test_tabular_diagnostics_do_not_disclose_results(monkeypatch, capsys, ok, context_chars):
    script = _load_script(monkeypatch, "smoke_tabular_read_employees")
    result = {
        "ok": ok,
        "error": PRIVATE,
        "llm_context_preview": PRIVATE,
        "llm_context_chars": context_chars,
        "output_downloads": [{"filename": PRIVATE}],
        "outputs": [{"output": PRIVATE}],
    }
    original = copy.deepcopy(result)
    fixture = Mock(return_value=b"local fixture")
    execute = Mock(return_value=result)
    monkeypatch.setattr(script, "_fixture_bytes", fixture)
    monkeypatch.setattr(script, "_simulate_execute_file", execute)
    assert script.main() == (0 if ok else 1)
    output = _output(capsys)
    assert output == {
        "ok": ok,
        "event": "tabular_read_smoke_completed" if ok else "tabular_read_smoke_failed",
    }
    assert execute.call_count == len(script.READ_PACKS)
    assert [call.args for call in execute.call_args_list] == [
        (pack_id, b"local fixture", name) for pack_id, name, _ in script.READ_PACKS
    ]
    assert [call.args for call in fixture.call_args_list] == [
        (kind,) for _, _, kind in script.READ_PACKS
    ]
    assert result == original


def test_tabular_fixture_error_does_not_disclose_exception(monkeypatch, capsys):
    script = _load_script(monkeypatch, "smoke_tabular_read_employees")
    fixture = Mock(side_effect=ValueError(PRIVATE))
    monkeypatch.setattr(script, "_fixture_bytes", fixture)
    execution = Mock(side_effect=AssertionError("must not execute after fixture failure"))
    monkeypatch.setattr(script, "_simulate_execute_file", execution)
    assert script.main() == 1
    output = _output(capsys)
    assert output == {"ok": False, "event": "tabular_read_smoke_failed"}
    assert fixture.call_count == len(script.READ_PACKS)
    execution.assert_not_called()


@pytest.mark.parametrize("generated_ok", [False, True])
def test_ppt_diagnostics_keep_private_presentation_only_in_processing(
    monkeypatch, capsys, generated_ok
):
    script = _load_script(monkeypatch, "smoke_ppt_employees")
    presentation = {
        "title": PRIVATE,
        "slides": [{PRIVATE: PRIVATE, "notes_generated": PRIVATE}],
        "slide_count": PRIVATE,
        PRIVATE: PRIVATE,
    }
    read_result = {
        "ok": True,
        "error": PRIVATE,
        "downloads": [],
        "result": {"outputs": [{"output": {"presentation": presentation}}]},
    }
    generated = {"ok": generated_ok, "error": PRIVATE, "downloads": []}
    original = copy.deepcopy((read_result, generated))
    execute = Mock(side_effect=[read_result, generated])
    build = Mock(return_value=b"x" * 600)
    _module(
        monkeypatch,
        "modstore_server.ppt_extract_runtime",
        minimal_pptx_fixture_bytes=lambda: b"fixture",
    )
    _module(monkeypatch, "modstore_server.pptx_export", build_pptx_from_presentation_json=build)
    monkeypatch.setattr(script, "_simulate_execute", execute)
    assert script.main() == 0
    output = _output(capsys)
    assert output["read"]["schema"] == {
        "top_key_count": 4,
        "slide_key_count": 2,
        "slide_count": 1,
        "has_notes_generated": True,
    }
    assert output["read"]["downloads"] == output["generate"]["downloads"] == 0
    assert output["generate"]["ok"] is generated_ok
    assert output["roundtrip"]["pptx_bytes"] == 600
    assert json.loads(execute.call_args_list[1].args[1]) == presentation
    build.assert_called_once_with(presentation)
    assert (read_result, generated) == original


@pytest.mark.parametrize("stage", ["read", "missing_json", "build"])
def test_ppt_failure_diagnostics_hide_private_errors(monkeypatch, capsys, stage):
    script = _load_script(monkeypatch, "smoke_ppt_employees")
    read_result = {
        "ok": stage != "read",
        "error": PRIVATE,
        "downloads": [],
        "result": {},
    }
    if stage == "build":
        read_result["result"] = {"outputs": [{"output": {"presentation": {"title": PRIVATE}}}]}
    results = [read_result, {"ok": False, "error": PRIVATE, "downloads": []}]
    _module(
        monkeypatch,
        "modstore_server.ppt_extract_runtime",
        minimal_pptx_fixture_bytes=lambda: b"fixture",
    )
    _module(
        monkeypatch,
        "modstore_server.pptx_export",
        build_pptx_from_presentation_json=Mock(side_effect=ValueError(PRIVATE)),
    )
    monkeypatch.setattr(script, "_simulate_execute", Mock(side_effect=results))
    assert script.main() == 1
    output = _output(capsys)
    if stage == "build":
        assert output["roundtrip"]["error"] == "pptx_build_failed"
    else:
        assert output["read"]["error"]


def test_ppt_roundtrip_parse_error_does_not_log_document_or_exception(
    monkeypatch, capsys, tmp_path
):
    script = _load_script(monkeypatch, "smoke_ppt_employees")
    artifact = tmp_path / "1" / "job" / "output.pptx"
    artifact.parent.mkdir(parents=True)
    original = b"x" * 1100
    artifact.write_bytes(original)
    results = [
        {
            "ok": True,
            "downloads": [],
            "result": {"outputs": [{"output": {"presentation": {"title": PRIVATE}}}]},
        },
        {
            "ok": True,
            "error": PRIVATE,
            "downloads": [{"job_id": "job", "filename": "output.pptx", "private": PRIVATE}],
        },
    ]
    _module(
        monkeypatch,
        "modstore_server.ppt_extract_runtime",
        minimal_pptx_fixture_bytes=lambda: b"fixture",
    )
    _module(monkeypatch, "modstore_server.pptx_export", build_pptx_from_presentation_json=Mock())
    _module(
        monkeypatch, "modstore_server.employee_api", _employee_download_jobs_root=lambda: tmp_path
    )
    _module(monkeypatch, "pptx", Presentation=Mock(side_effect=ValueError(PRIVATE)))
    monkeypatch.setattr(script, "_simulate_execute", Mock(side_effect=results))
    assert script.main() == 0
    output = _output(capsys)
    assert output["roundtrip"]["pptx_parse_error"] == "pptx_parse_failed"
    assert output["roundtrip"]["pptx_bytes"] == len(original)
    assert artifact.read_bytes() == original


@pytest.mark.parametrize("stage", ["word", "prepare_json", "report_failed", "report_ok"])
def test_word_report_diagnostics_do_not_expose_private_context(monkeypatch, capsys, stage):
    script = _load_script(monkeypatch, "smoke_exam_word_to_report")
    payload = json.dumps({"body": PRIVATE}).encode()
    word = {
        "ok": stage != "word",
        "error": PRIVATE,
        "output_downloads": [],
        "llm_context_text": "### outputs/document_full.json\n" + payload.decode(),
    }
    report_ok = stage == "report_ok"
    report = {
        "ok": report_ok,
        "error": PRIVATE,
        "output_downloads": (
            [{"filename": "quantitative_report.html", "private": PRIVATE}] if report_ok else []
        ),
    }
    original = copy.deepcopy((word, report))
    execute = Mock(side_effect=[word, report])
    _module(
        monkeypatch, "modstore_server.word_extract_runtime", minimal_docx_bytes=lambda: b"fixture"
    )
    monkeypatch.setattr(script, "_simulate_execute_file", execute)
    if stage == "prepare_json":
        monkeypatch.setattr(
            script, "_json_bytes_from_word_result", Mock(side_effect=ValueError(PRIVATE))
        )
    assert script.main() == (0 if report_ok else 1)
    output = _output(capsys)
    assert output["ok"] is report_ok
    if stage in {"word", "prepare_json"}:
        assert output["stage"] == stage
        assert execute.call_count == 1
    else:
        assert execute.call_args_list[1].args[1] == payload
        assert output["report_downloads"] == int(report_ok)
    assert (word, report) == original


@pytest.mark.parametrize(
    "name",
    [
        "publish_trademark_generation_employee",
        "publish_json_report_employee",
        "publish_avatar_generation_employee",
    ],
)
@pytest.mark.parametrize(
    "stage", ["manifest_missing", "author_missing", "alignment_failed", "published"]
)
def test_publish_diagnostics_preserve_validation_and_archive_bytes_without_real_publication(
    monkeypatch, capsys, tmp_path, name, stage
):
    script = _load_script(monkeypatch, name)
    library = tmp_path / PRIVATE
    manifest_path = library / script.PKG_ID / "manifest.json"
    manifest = {"id": script.PKG_ID, "version": "1.0.0", "private": PRIVATE}
    if stage != "manifest_missing":
        manifest_path.parent.mkdir(parents=True)
        manifest_path.write_text(json.dumps(manifest))
    archive = b"synthetic-signed-archive:" + PRIVATE.encode()
    saved = {
        "version": "1.0.0",
        "name": PRIVATE,
        "description": PRIVATE,
        "industry": PRIVATE,
        "stored_filename": PRIVATE,
        "sha256": "a" * 64,
    }
    row = SimpleNamespace(id=17)
    db = MagicMock()
    db.__enter__.return_value = db
    user_model, catalog_model = MagicMock(), MagicMock()
    users, items = MagicMock(), MagicMock()
    users.filter.return_value.first.return_value = (
        None if stage == "author_missing" else SimpleNamespace(id=1)
    )
    users.order_by.return_value.first.return_value = None
    items.filter.return_value.first.return_value = row
    db.query.side_effect = lambda model: users if model is user_model else items
    checked_paths = []

    def alignment(record, path):
        assert record["id"] == script.PKG_ID
        assert path.read_bytes() == archive
        checked_paths.append(path)
        return [PRIVATE, PRIVATE] if stage == "alignment_failed" else []

    def append(record, path):
        assert stage == "published"
        assert path.read_bytes() == archive
        return saved

    append_mock, build, upsert, mirror = (
        Mock(side_effect=append),
        Mock(return_value=archive),
        Mock(),
        Mock(),
    )
    _module(
        monkeypatch,
        "modstore_server.catalog_store",
        append_package=append_mock,
        package_manifest_alignment_errors=Mock(side_effect=alignment),
    )
    _module(
        monkeypatch, "modstore_server.catalog_sync", upsert_catalog_item_from_xc_package_dict=upsert
    )
    _module(
        monkeypatch,
        "modstore_server.employee_asset_pipeline",
        build_employee_pack_zip_for_library=build,
        mirror_catalog_file_to_market_files=mirror,
    )
    _module(
        monkeypatch, "modstore_server.mod_scaffold_runner", modstore_library_path=lambda: library
    )
    _module(
        monkeypatch,
        "modstore_server.models",
        CatalogItem=catalog_model,
        User=user_model,
        get_session_factory=lambda: lambda: db,
        init_db=Mock(),
    )
    _module(
        monkeypatch, "modstore_server.market_catalog_api", _invalidate_market_catalog_caches=Mock()
    )
    assert script.main() == (0 if stage == "published" else 2 if stage == "author_missing" else 1)
    output = _output(capsys)
    assert output["ok"] is (stage == "published")
    assert not any(path.exists() for path in checked_paths)
    if stage == "published":
        assert output == {"ok": True, "pkg_id": script.PKG_ID, "catalog_item_id": 17}
        append_mock.assert_called_once()
        upsert.assert_called_once_with(db, saved, author_id=1)
        db.commit.assert_called_once()
        assert row.stored_filename == saved["stored_filename"]
        assert row.sha256 == saved["sha256"]
        if name == "publish_trademark_generation_employee":
            mirror.assert_called_once_with(saved["stored_filename"])
    else:
        append_mock.assert_not_called()
        upsert.assert_not_called()
        db.commit.assert_not_called()
        if stage == "alignment_failed":
            assert output["error"] == "manifest_alignment_failed"
            assert output["error_count"] == 2
    if stage != "manifest_missing":
        assert json.loads(manifest_path.read_text()) == manifest
        assert build.call_args.args[1] == manifest


@pytest.mark.parametrize("ok", [False, True])
def test_chart_publisher_does_not_dump_private_results(monkeypatch, capsys, ok):
    script = _load_script(monkeypatch, "publish_kitten_chart_employees")
    result = {
        "ok": ok,
        "pkg_id": PRIVATE,
        "error": PRIVATE,
        "errors": [PRIVATE],
        "stored_filename": PRIVATE,
        "catalog_item_id": PRIVATE,
    }
    original = copy.deepcopy(result)
    publish = Mock(return_value=result)
    monkeypatch.setattr(script, "_publish_one", publish)
    _module(monkeypatch, "modstore_server.models", init_db=Mock())
    _module(
        monkeypatch, "modstore_server.market_catalog_api", _invalidate_market_catalog_caches=Mock()
    )
    assert script.main() == (0 if ok else 1)
    output = _output(capsys)
    assert output == {
        "ok": ok,
        "event": (
            "chart_employee_publication_completed" if ok else "chart_employee_publication_failed"
        ),
    }
    assert result == original
    assert publish.call_count == len(script.CHART_EMPLOYEES)
    assert [call.args for call in publish.call_args_list] == [
        (meta,) for meta in script.CHART_EMPLOYEES
    ]


def test_chart_publisher_keeps_metadata_out_of_diagnostics(monkeypatch, capsys):
    script = _load_script(monkeypatch, "publish_kitten_chart_employees")
    metadata = {**script.CHART_EMPLOYEES[0], "pkg_id": PRIVATE, "name": PRIVATE}
    original = copy.deepcopy(metadata)
    monkeypatch.setattr(script, "CHART_EMPLOYEES", [metadata])
    publish = Mock(return_value={"ok": True, "stored_filename": PRIVATE})
    monkeypatch.setattr(script, "_publish_one", publish)
    _module(monkeypatch, "modstore_server.models", init_db=Mock())
    _module(
        monkeypatch, "modstore_server.market_catalog_api", _invalidate_market_catalog_caches=Mock()
    )
    assert script.main() == 0
    assert _output(capsys) == {
        "ok": True,
        "event": "chart_employee_publication_completed",
    }
    publish.assert_called_once_with(metadata)
    assert metadata == original
