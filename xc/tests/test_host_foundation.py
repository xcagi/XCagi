from app.mod_sdk.host_foundation import (
    HOST_FOUNDATION_EMPLOYEE_PACK_ID,
    catalog_store_collection,
    host_foundation_catalog_row,
    is_host_foundation_employee_pack,
    is_infrastructure_mod_hidden_from_store,
)


def test_bridge_hidden_from_store():
    assert is_infrastructure_mod_hidden_from_store("xcagi-planner-bridge")
    assert is_infrastructure_mod_hidden_from_store("xcagi-workflow-employee-phone")
    assert not is_infrastructure_mod_hidden_from_store(HOST_FOUNDATION_EMPLOYEE_PACK_ID)


def test_host_foundation_catalog_row():
    row = host_foundation_catalog_row(installed=False)
    assert row["id"] == HOST_FOUNDATION_EMPLOYEE_PACK_ID
    assert row["artifact"] == "employee_pack"
    assert catalog_store_collection(row) == "host_foundation"


def test_is_host_foundation_employee_pack():
    assert is_host_foundation_employee_pack(HOST_FOUNDATION_EMPLOYEE_PACK_ID)
    assert not is_host_foundation_employee_pack("xcagi-planner-bridge")


def test_catalog_store_collection_keeps_host_foundation_authoritative():
    row = {
        "id": HOST_FOUNDATION_EMPLOYEE_PACK_ID,
        "artifact": "employee_pack",
        "store_collection": "workflow_employee",
    }
    assert catalog_store_collection(row) == "host_foundation"


def test_inject_normalizes_remote_host_foundation_row(monkeypatch):
    import app.mod_sdk.host_foundation as hf
    from app.application.mod_store.projection import (
        inject_host_foundation_row,
        remote_to_mod_info,
    )

    monkeypatch.setattr(hf, "is_host_foundation_pack_installed", lambda: True)
    available = [
        {
            "id": HOST_FOUNDATION_EMPLOYEE_PACK_ID,
            "artifact": "employee_pack",
            "store_collection": "workflow_employee",
            "is_installed": False,
        }
    ]
    inject_host_foundation_row(available, set())
    assert available[0]["store_collection"] == "host_foundation"
    assert available[0]["is_installed"] is True

    mapped = remote_to_mod_info(
        {
            "id": HOST_FOUNDATION_EMPLOYEE_PACK_ID,
            "artifact": "employee_pack",
            "store_collection": "workflow_employee",
        },
        set(),
        base_url=lambda: "http://local",
    )
    assert mapped["store_collection"] == "host_foundation"
