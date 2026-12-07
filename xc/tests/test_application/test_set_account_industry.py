"""Account registration failure and retired industry writer regression."""

from __future__ import annotations

import sqlite3
from unittest.mock import patch

from app.application import account_registration


def test_module_installation_has_no_duplicate_account_industry_writer():
    assert not hasattr(account_registration, "set_account_industry")


def test_registration_database_failure_is_logged(caplog):
    from app.application.account_registration import apply_account_profile_on_register

    with patch(
        "app.db.session.get_db", side_effect=sqlite3.OperationalError("db down")
    ) as database:
        assert apply_account_profile_on_register("fixture-user") is None
    database.assert_called_once_with()
    assert "apply_account_profile_on_register failed for fixture-user" in caplog.text
