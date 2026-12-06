import pytest

from app.domain.shared_services import kellai_credentials


@pytest.fixture
def kellai_keyring(monkeypatch, trusted_actor):
    class Keyring:
        def __init__(self):
            self.records = {}

        def set_password(self, service, ref, value):
            self.records[(service, ref)] = value

        def get_password(self, service, ref):
            return self.records.get((service, ref))

        def delete_password(self, service, ref):
            self.records.pop((service, ref))

    from app.application.elt.audit import _ensure_table
    from app.db.session import get_db

    with get_db() as db:
        _ensure_table(db)
    backend = Keyring()
    monkeypatch.setattr(kellai_credentials, "_backend", lambda: backend)
    return backend
