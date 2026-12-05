"""An uncertain desktop acknowledgement cannot dispatch a second employee."""

from app.application.group_chat.employee_transport import EmployeeTransport
from app.application.group_chat.protocols import EmployeeProviders


def test_uncertain_relay_create_never_falls_back():
    calls: list[str] = []

    class Relay:
        def list_desktops(self, *, user_id):
            return [{"relay_id": "r1", "status": "paired"}]

        def create_task(self, **kwargs):
            calls.append("create")
            raise OSError("acknowledgement lost")

    def forbidden(_employee_id):
        raise AssertionError("Uncertain dispatch must not start another executor")

    transport = EmployeeTransport(EmployeeProviders(relay=Relay, super_employee=forbidden))
    result = transport.create_super_employee_relay_task(
        employee_id="codex-super-employee",
        task="原工单",
        input_data={"work_order_id": "wo1"},
        user_id=1,
    )
    assert calls == ["create"]
    assert result["status"] == "unknown"
    assert result["reconciliation_required"] is True
