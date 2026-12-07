"""Wire the spawned production executor to the ephemeral HTTP peer and synthetic OS keyring."""

import json
import os
from pathlib import Path

from app.application.agent_orchestrator.tool_executor import AgentToolExecutor


class LoopbackKellaiExecutor(AgentToolExecutor):
    def execute(self, step, *, runtime_context=None):
        from app.domain.shared_services import kellai_binding_store as store
        from app.domain.shared_services import kellai_credentials
        from app.infrastructure import kellai_client

        folder = Path(os.environ["XCAGI_KELLAI_TEST_DIRECTORY"])
        info = json.loads((folder / "gateway.json").read_text())
        assert type(info["port"]) is int and 0 < info["port"] <= 65535
        kellai_client._BASE = f"http://127.0.0.1:{info['port']}/api/kellai/integrations/xcmax/"
        store._store_path = lambda: folder / "binding.json"
        binding = json.loads(store._store_path().read_text())["connection"]
        synthetic_ref = binding["credential_ref"]

        class IsolatedKeyring:
            def get_password(self, service, ref):
                if service == "com.xcagi.fhd.kellai" and ref == synthetic_ref:
                    return "test-token-" + "x" * 40
                return None

        kellai_credentials._backend = IsolatedKeyring
        return super().execute(step, runtime_context=runtime_context)
