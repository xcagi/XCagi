from __future__ import annotations

import hashlib
import http.client
import importlib.util
import io
import json
import zipfile
from pathlib import Path
from urllib.error import HTTPError

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "publish_modstore.py"
SPEC = importlib.util.spec_from_file_location("publish_modstore", SCRIPT)
assert SPEC and SPEC.loader
publisher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publisher)


@pytest.fixture
def signing_key(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from app.infrastructure.mods import trusted_keys

    key = Ed25519PrivateKey.generate()
    path = tmp_path / "synthetic-signing.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    monkeypatch.setattr(
        trusted_keys,
        "TRUSTED_MOD_PUBLIC_KEYS_PEM",
        (
            key.public_key()
            .public_bytes(
                serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
            )
            .decode(),
        ),
    )
    return path


def _package(path: Path, private_key: Path) -> str:
    manifest = {
        "id": "receipt-verifier",
        "name": "Receipt Verifier",
        "version": "1.2.3",
        "public_listing": True,
        "backend": {"entry": "blueprints", "init": "mod_init"},
        "frontend": {"routes": "routes"},
    }
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("backend/blueprints.py", "# route\n")
        archive.writestr("frontend/routes.js", "export default []\n")
    from app.infrastructure.mods.package_signing import sign_members

    with zipfile.ZipFile(path) as archive:
        signature = sign_members(
            [(name, archive.read(name)) for name in archive.namelist()], manifest, private_key
        )
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr("META-INF/signature.json", signature)
    return hashlib.sha256(path.read_bytes()).hexdigest()


class _Response:
    def __init__(self, value: dict | bytes, status: int = 200):
        self.status = status
        self._raw = value if isinstance(value, bytes) else json.dumps(value).encode()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self) -> bytes:
        return self._raw


def test_metadata_uses_industry_id_for_catalog_column() -> None:
    metadata = publisher._metadata(
        {
            "id": "attendance-industry",
            "version": "1.0.7",
            "public_listing": True,
            "industry": {"id": "考勤", "description": "x" * 2900},
        },
        package_sha256="a" * 64,
        source_repository="xcagi/XCagi",
        source_sha="b" * 40,
        workflow_run_id="1",
    )
    assert metadata["industry"] == "考勤"


def test_metadata_rejects_an_industry_that_cannot_fit_the_catalog_column() -> None:
    with pytest.raises(publisher.PublishError, match="industry"):
        publisher._metadata(
            {"id": "sample", "version": "1.0.0", "public_listing": True, "industry": "x" * 65},
            package_sha256="a" * 64,
            source_repository="xcagi/XCagi",
            source_sha="b" * 40,
            workflow_run_id="1",
        )


def test_publish_verifies_review_listing_and_download(tmp_path: Path, signing_key) -> None:
    package = tmp_path / "receipt-verifier-1.2.3.xcmod"
    digest = _package(package, signing_key)
    calls: list[tuple[str, str]] = []

    def opener(request, timeout=0):
        del timeout
        url = request.full_url
        calls.append((request.get_method(), url))
        if request.get_method() == "POST":
            assert request.headers["Authorization"] == "Bearer test-token"
            return _Response(
                {
                    "ok": True,
                    "idempotent": False,
                    "semantic_indexed": False,
                    "package": {"id": "receipt-verifier", "version": "1.2.3", "sha256": digest},
                    "review": {"summary": {"pass": True, "average": 96}},
                }
            )
        if url.endswith("/v1/packages/receipt-verifier/1.2.3"):
            return _Response({"id": "receipt-verifier", "version": "1.2.3", "sha256": digest})
        if "/api/market/catalog?" in url:
            return _Response(
                {
                    "items": [
                        {
                            "id": 42,
                            "pkg_id": "receipt-verifier",
                            "version": "1.2.3",
                            "compliance_status": "approved",
                            "product_type": "module",
                            "material_category": "mod_asset",
                        }
                    ],
                    "total": 1,
                }
            )
        if url.endswith("/v1/packages/receipt-verifier/1.2.3/download"):
            return _Response(package.read_bytes())
        raise AssertionError(url)

    receipt = publisher.publish_package(
        package,
        base_url="https://store.example",
        token="test-token",
        source_repository="owner/repo",
        source_sha="a" * 40,
        workflow_run_id="12345",
        opener=opener,
    )

    assert receipt["status"] == "published"
    assert receipt["sha256"] == digest
    assert receipt["semantic_indexed"] is False
    assert receipt["catalog_item_id"] == 42
    assert receipt["material_category"] == "mod_asset"
    assert [method for method, _ in calls] == ["POST", "GET", "GET", "GET", "GET"]
    assert "material_category=mod_asset" in calls[3][1]


def test_publish_fails_closed_when_public_listing_is_missing(tmp_path: Path, signing_key) -> None:
    package = tmp_path / "receipt-verifier-1.2.3.xcmod"
    digest = _package(package, signing_key)

    def opener(request, timeout=0):
        del timeout
        if request.get_method() == "POST":
            return _Response(
                {
                    "ok": True,
                    "package": {"sha256": digest},
                    "review": {"summary": {"pass": True}},
                }
            )
        if "/api/market/catalog?" in request.full_url:
            return _Response({"items": [], "total": 0})
        return _Response({"sha256": digest})

    with pytest.raises(publisher.PublishError, match="not uniquely visible"):
        publisher.publish_package(
            package,
            base_url="https://store.example",
            token="test-token",
            source_repository="owner/repo",
            source_sha="b" * 40,
            workflow_run_id="9",
            opener=opener,
        )


def test_http_error_does_not_echo_token(tmp_path: Path, signing_key) -> None:
    package = tmp_path / "receipt-verifier-1.2.3.xcmod"
    _package(package, signing_key)

    def opener(request, timeout=0):
        del request, timeout
        raise HTTPError("https://store.example/v1/packages", 403, "denied", {}, io.BytesIO(b"no"))

    with pytest.raises(publisher.PublishError) as exc:
        publisher.publish_package(
            package,
            base_url="https://store.example",
            token="super-secret-token",
            source_repository="owner/repo",
            source_sha="c" * 40,
            workflow_run_id="10",
            opener=opener,
        )
    assert "super-secret-token" not in str(exc.value)


def test_duty_roster_parser_finds_nested_ids(tmp_path: Path) -> None:
    roster = tmp_path / "duty.json"
    roster.write_text(
        json.dumps({"areas": {"ops": {"ids": ["internal-one"]}}, "ids": ["top-level"]}),
        encoding="utf-8",
    )
    assert publisher._duty_employee_ids(roster) == {"internal-one", "top-level"}


@pytest.mark.parametrize(
    "classification",
    [
        {},
        {"public_listing": False},
        {"public_listing": True, "owner_user_id": 5},
        {"public_listing": True, "artifact": "customer_delivery_seed"},
        {"public_listing": True, "visibility": "private"},
    ],
)
def test_unclassified_and_private_packages_never_send_a_request(tmp_path, classification):
    package = tmp_path / "private.xcmod"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "manifest.json", json.dumps({"id": "private-mod", "version": "1.0.0", **classification})
        )
    calls = []
    with pytest.raises(publisher.PublishError):
        publisher.publish_package(
            package,
            base_url="https://store.example",
            token="test",
            source_repository="owner/repo",
            source_sha="a" * 40,
            workflow_run_id="1",
            opener=lambda *a, **k: calls.append(a),
        )
    assert calls == []


def test_public_package_without_signature_never_uploads(tmp_path):
    package = tmp_path / "unsigned.xcmod"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"id": "public", "version": "1.0.0", "public_listing": True}),
        )
    calls = []
    with pytest.raises(publisher.PublishError, match="signed package required"):
        publisher.publish_package(
            package,
            base_url="https://store.example",
            token="test",
            source_repository="owner/repo",
            source_sha="a" * 40,
            workflow_run_id="1",
            opener=lambda *a, **k: calls.append(a),
        )
    assert calls == []


@pytest.mark.parametrize("artifact", ["employee_pack", "mod"])
def test_retired_identity_cannot_upload_under_another_artifact(tmp_path, artifact):
    roster = tmp_path / "duty.json"
    roster.write_text(json.dumps({"retired_employee_ids": ["former-role"]}))
    package = tmp_path / "former.xcmod"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {
                    "id": "Former-Role",
                    "version": "1.2.0",
                    "artifact": artifact,
                    "public_listing": True,
                }
            ),
        )
    requests = []
    with pytest.raises(publisher.PublishError, match="retired duty employee"):
        publisher.publish_package(
            package,
            base_url="https://store.example",
            token="test",
            source_repository="owner/repo",
            source_sha="a" * 40,
            workflow_run_id="1",
            duty_roster=roster,
            opener=lambda *args, **kwargs: requests.append(args),
        )
    assert requests == []


@pytest.mark.parametrize(
    "kind,category,artifact",
    [
        ("module", "mod_asset", "mod"),
        ("employee", "ai_employee", "employee_pack"),
        ("employee", "ai_employee", "mod"),  # historical mod-format employee
    ],
)
def test_catalog_category_readback_preserves_server_product_type(kind, category, artifact):
    row = {
        "id": 42,
        "pkg_id": "pair",
        "version": "1.0.0",
        "product_type": kind,
        "material_category": category,
        "compliance_status": "approved",
    }
    calls = []

    def opener(request, timeout=0):
        calls.append(request.full_url)
        assert request.get_method() == "GET"
        assert "Authorization" not in request.headers
        return _Response({"items": [row]})

    assert (
        publisher._verify_market_listing(
            "https://store.example", "pair", "1.0.0", artifact, opener=opener
        )
        == row
    )
    assert len(calls) == 2
    assert f"material_category={category}" in calls[1]


@pytest.mark.parametrize(
    "case",
    [
        "missing_approval",
        "wrong_class",
        "missing_category",
        "empty_category",
        "different_id",
        "different_type",
        "different_category",
        "duplicate",
        "unapproved_category",
        "null_items",
        "numeric_items",
        "mixed_items",
        "boolean_filtered_id",
        "float_filtered_id",
    ],
)
def test_catalog_category_readback_rejects_incomplete_or_conflicting_receipts(case):
    row = {
        "id": 42,
        "pkg_id": "pair",
        "version": "1.0.0",
        "product_type": "employee",
        "material_category": "ai_employee",
        "compliance_status": "approved",
    }
    initial, filtered = [dict(row)], [dict(row)]
    if case == "missing_approval":
        initial[0].pop("compliance_status")
    elif case == "wrong_class":
        initial[0].update(product_type="module", material_category="mod_asset")
    elif case == "missing_category":
        initial[0].pop("material_category")
    elif case == "empty_category":
        filtered = []
    elif case == "different_id":
        filtered[0]["id"] = 43
    elif case == "different_type":
        filtered[0]["product_type"] = "module"
    elif case == "different_category":
        filtered[0]["material_category"] = "mod_asset"
    elif case == "duplicate":
        filtered.append(dict(row))
    elif case == "unapproved_category":
        filtered[0]["compliance_status"] = "pending"
    elif case == "null_items":
        initial = None
    elif case == "numeric_items":
        filtered = 17
    elif case == "mixed_items":
        initial.append("invalid")
    elif case in {"boolean_filtered_id", "float_filtered_id"}:
        initial[0]["id"] = 1
        filtered[0]["id"] = True if case == "boolean_filtered_id" else 1.0

    def opener(request, timeout=0):
        return _Response(
            {"items": filtered if "material_category=" in request.full_url else initial}
        )

    with pytest.raises(publisher.PublishError):
        publisher._verify_market_listing(
            "https://store.example", "pair", "1.0.0", "employee_pack", opener=opener
        )


@pytest.mark.parametrize("reader", [publisher._request_json, publisher._download_sha256])
@pytest.mark.parametrize("phase", ["open", "read"])
def test_publication_transport_failure_is_normalized(reader, phase):
    class BrokenResponse(_Response):
        def read(self):
            raise http.client.IncompleteRead(b"private response bytes", 8)

    def opener(request, timeout=0):
        if phase == "open":
            raise http.client.BadStatusLine("private response bytes")
        return BrokenResponse(b"")

    with pytest.raises(publisher.PublishError) as exc:
        reader("https://store.example/catalog", opener=opener)
    assert "private response bytes" not in str(exc.value)
    assert isinstance(exc.value.__cause__, http.client.HTTPException)


def test_unreadable_http_error_body_preserves_http_status():
    class BrokenBody(io.BytesIO):
        def read(self, *args):
            raise http.client.IncompleteRead(b"private response bytes", 8)

    def opener(request, timeout=0):
        raise HTTPError(request.full_url, 502, "bad gateway", {}, BrokenBody())

    with pytest.raises(publisher.PublishError, match="HTTP 502") as exc:
        publisher._request_json("https://store.example/catalog", opener=opener)
    assert "error response body unavailable" in str(exc.value)
    assert "private response bytes" not in str(exc.value)


@pytest.mark.parametrize(
    "ok,summary",
    [
        ("false", {"pass": True}),
        (1, {"pass": True}),
        (True, [1]),
        (True, {"pass": "false"}),
        (True, {"pass": 1}),
        (True, {"pass": False}),
    ],
)
def test_publish_rejects_nonboolean_or_malformed_review_receipt(tmp_path, signing_key, ok, summary):
    package = tmp_path / "receipt-verifier-1.2.3.xcmod"
    digest = _package(package, signing_key)
    methods = []

    def opener(request, timeout=0):
        methods.append(request.get_method())
        assert request.get_method() == "POST"
        return _Response(
            {
                "ok": ok,
                "package": {"sha256": digest},
                "review": {"summary": summary},
            }
        )

    with pytest.raises(publisher.PublishError, match="upload response"):
        publisher.publish_package(
            package,
            base_url="https://store.example",
            token="test-token",
            source_repository="owner/repo",
            source_sha="a" * 40,
            workflow_run_id="12345",
            opener=opener,
        )
    assert methods == ["POST"]
