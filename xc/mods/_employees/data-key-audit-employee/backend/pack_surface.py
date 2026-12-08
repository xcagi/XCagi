"""Use the host's existing admitted employee pack execution route."""

import os

from app.mod_sdk.employee_pack_runtime import build_employee_pack

globals().update(
    build_employee_pack(
        "data-key-audit-employee", "data_key_audit_employee", "业务数据主键质检员", os.path.dirname(__file__)
    )
)
