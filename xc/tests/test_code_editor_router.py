"""code-editor 路由单测（不依赖 backend/tests 的 PostgreSQL conftest）。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.fastapi_routes.code_editor import router as code_editor_router
from app.infrastructure.auth.dependencies import get_logged_in_user
from tests.fixtures.backend_ci_isolation import isolated_login_host_db as isolated_login_host_db
from tests.fixtures.code_editor_db import editor_database as editor_database


@pytest.fixture
def client(request) -> TestClient:
    request.getfixturevalue("editor_database")
    app = FastAPI()
    app.dependency_overrides[get_logged_in_user] = lambda: SimpleNamespace(id=1, tenant_id=10)
    app.include_router(code_editor_router)
    with TestClient(app) as c:
        yield c


def test_code_editor_status(client: TestClient) -> None:
    r = client.get("/api/code-editor/status")
    assert r.status_code == 200
    j = r.json()
    assert j.get("success") is True
    assert j.get("phase") == "edit_diff_apply"
    assert "analyze_readonly" in (j.get("capabilities") or [])
    assert "apply_p2" in (j.get("capabilities") or [])
    assert "propose_new_file" in (j.get("capabilities") or [])
    assert "draft_p2" not in j["capabilities"]
    assert j.get("version") == 4


def test_code_editor_analyze_no_path(client: TestClient) -> None:
    r = client.post("/api/code-editor/analyze", json={"message": "x"})
    assert r.status_code == 200
    body = r.json()
    assert body.get("success") is True
    assert body.get("kind") == "noop"


def test_code_editor_analyze_text_preview(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    (tmp_path / "note.txt").write_text("hello brain", encoding="utf-8")
    r = client.post("/api/code-editor/analyze", json={"path": "note.txt", "message": "peek"})
    assert r.status_code == 200
    body = r.json()
    assert body.get("success") is True
    assert body.get("kind") == "text_preview"
    assert "hello brain" in (body.get("preview") or "")


def test_code_editor_analyze_escape_rejected(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    r = client.post("/api/code-editor/analyze", json={"path": "../outside.txt"})
    assert r.status_code == 400


def test_code_editor_edit_diff_apply_flow(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("FHD_AI_ELEVATED_TOKEN", "sekrit")
    (tmp_path / "x.txt").write_text("line1\n", encoding="utf-8")
    r_edit = client.post(
        "/api/code-editor/edit", json={"path": "x.txt", "new_content": "line1\nline2\n"}
    )
    assert r_edit.status_code == 200
    body = r_edit.json()
    assert body.get("success") is True
    edit_id = body.get("edit_id")
    assert isinstance(edit_id, str) and edit_id
    assert "line2" in (body.get("unified_diff") or "")

    r_diff = client.get(f"/api/code-editor/diff/{edit_id}")
    assert r_diff.status_code == 200
    assert "line2" in (r_diff.json().get("unified_diff") or "")

    r_apply_bad = client.post(f"/api/code-editor/apply/{edit_id}", json={})
    assert r_apply_bad.status_code == 403

    r_apply = client.post(
        f"/api/code-editor/apply/{edit_id}",
        json={},
        headers={"X-XCAGI-AI-Tier": "p2", "X-XCAGI-Elevated-Token": "sekrit"},
    )
    assert r_apply.status_code == 200
    assert r_apply.json().get("created") is False
    assert (tmp_path / "x.txt").read_text(encoding="utf-8") == "line1\nline2\n"

    r_apply_again = client.post(
        f"/api/code-editor/apply/{edit_id}",
        json={},
        headers={"X-XCAGI-AI-Tier": "p2", "X-XCAGI-Elevated-Token": "sekrit"},
    )
    assert r_apply_again.status_code == 404


def test_code_editor_apply_conflict_restores_proposal(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("FHD_AI_ELEVATED_TOKEN", "sekrit")
    (tmp_path / "y.txt").write_text("a", encoding="utf-8")
    r_edit = client.post("/api/code-editor/edit", json={"path": "y.txt", "new_content": "b"})
    edit_id = r_edit.json()["edit_id"]
    (tmp_path / "y.txt").write_text("changed", encoding="utf-8")
    r_apply = client.post(
        f"/api/code-editor/apply/{edit_id}",
        json={},
        headers={"X-XCAGI-AI-Tier": "p2", "X-XCAGI-Elevated-Token": "sekrit"},
    )
    assert r_apply.status_code == 409
    r_diff = client.get(f"/api/code-editor/diff/{edit_id}")
    assert r_diff.status_code == 200


def test_code_editor_edit_missing_path_without_flag_404(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    (tmp_path / "dir").mkdir()
    r = client.post(
        "/api/code-editor/edit",
        json={"path": "dir/missing.txt", "new_content": "x"},
    )
    assert r.status_code == 404


def test_code_editor_create_if_missing_apply(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("FHD_AI_ELEVATED_TOKEN", "sekrit")
    (tmp_path / "nest").mkdir()
    r_edit = client.post(
        "/api/code-editor/edit",
        json={
            "path": "nest/new_file.md",
            "new_content": "# hi\n",
            "create_if_missing": True,
        },
    )
    assert r_edit.status_code == 200
    assert r_edit.json().get("is_new_file") is True
    edit_id = r_edit.json()["edit_id"]
    r_apply = client.post(
        f"/api/code-editor/apply/{edit_id}",
        json={},
        headers={"X-XCAGI-AI-Tier": "p2", "X-XCAGI-Elevated-Token": "sekrit"},
    )
    assert r_apply.status_code == 200
    assert r_apply.json().get("created") is True
    assert (tmp_path / "nest" / "new_file.md").read_text(encoding="utf-8") == "# hi\n"


def test_code_editor_create_if_missing_bad_extension(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    (tmp_path / "nest").mkdir()
    r = client.post(
        "/api/code-editor/edit",
        json={
            "path": "nest/blob.dat",
            "new_content": "x",
            "create_if_missing": True,
        },
    )
    assert r.status_code == 400


def test_code_editor_apply_new_file_conflict_when_path_appears(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("FHD_AI_ELEVATED_TOKEN", "sekrit")
    (tmp_path / "nest").mkdir()
    r_edit = client.post(
        "/api/code-editor/edit",
        json={
            "path": "nest/collision.txt",
            "new_content": "from proposal\n",
            "create_if_missing": True,
        },
    )
    edit_id = r_edit.json()["edit_id"]
    (tmp_path / "nest" / "collision.txt").write_text("race", encoding="utf-8")
    r_apply = client.post(
        f"/api/code-editor/apply/{edit_id}",
        json={},
        headers={"X-XCAGI-AI-Tier": "p2", "X-XCAGI-Elevated-Token": "sekrit"},
    )
    assert r_apply.status_code == 409
    r_diff = client.get(f"/api/code-editor/diff/{edit_id}")
    assert r_diff.status_code == 200


def test_code_editor_draft_requires_p2(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    (tmp_path / "a.py").write_text("x=1\n", encoding="utf-8")
    r = client.post("/api/code-editor/draft", json={"path": "a.py", "instruction": "add y"})
    assert r.status_code == 403


def test_unavailable_draft_requires_a_session_and_elevation_before_returning_503(
    monkeypatch, tmp_path, isolated_login_host_db
):
    from app.db.models import User
    from app.db.session import get_host_db
    from app.infrastructure.session.session_manager import SessionManager

    with get_host_db() as db:
        user = User(username="draft-fixture", password="unused")
        db.add(user)
        db.flush()
        session = SessionManager().create_session_with_db(db, user.id)["session_id"]

    source = tmp_path / "module.py"
    original = b"    return 1\n\n"
    source.write_bytes(original)
    monkeypatch.setenv("WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("FHD_AI_ELEVATED_TOKEN", "test-claim")
    original_open = Path.open
    source_access = []

    def record_source_access(path, *args, **kwargs):
        if path == source:
            source_access.append(path)
        return original_open(path, *args, **kwargs)

    app = FastAPI()
    app.include_router(code_editor_router)
    url = "/api/code-editor/draft"
    body = {"path": source.name, "instruction": "update the file"}
    with monkeypatch.context() as scoped, TestClient(app, raise_server_exceptions=False) as client:
        scoped.setattr(Path, "open", record_source_access)
        assert client.post(url, json=body).status_code == 401
        client.headers["X-Session-ID"] = session
        assert client.post(url, json=body).status_code == 403
        client.headers["X-XCAGI-AI-Tier"] = "p2"
        assert client.post(url, json=body).status_code == 403
        client.headers["X-XCAGI-Elevated-Token"] = "test-claim"
        response = client.post(url, json=body)
        assert source_access == []
        assert response.status_code == 503
        assert response.json()["detail"]["code"] == "CODE_DRAFT_UNAVAILABLE"
    assert source.read_bytes() == original
