"""Start a real isolated Kellai application with a single synthetic Chatwoot contact."""

import json
import os
import socket
import sys
from pathlib import Path

import uvicorn

from app.channels import config_store
from app.channels.chatwoot import ChatwootSettings
from app.main import create_app
from app.services import auth, xcmax_integration
from app.services.pipeline import create_customer, save_pipeline
from app.services.tenant_context import tenant_scope


def main():
    account = auth.register_user(
        email="contract@example.test", password=os.urandom(32).hex(), display_name="Contract"
    )
    assert account["success"]
    actor = account["user"]
    team = int(actor["team_id"])
    with tenant_scope(team):
        config_store.save(
            "chatwoot",
            {
                "base_url": sys.argv[1],
                "account_id": 7,
                "inbox_id": 11,
                "api_access_token": "isolated-provider",
            },
            enabled=True,
        )
        target = ChatwootSettings.load().target(28)
        customer = create_customer({"name": "Contract recipient"})
        customer["channel_contacts"] = {"chatwoot": target}
        save_pipeline(customer)
        xcmax_integration._write(
            {
                "connection": {
                    "access_token": os.environ["TEST_PAIRING_TOKEN"],
                    "connection_id": "test-binding",
                    "authorized_scopes": [
                        "channels.read",
                        "customer_conversations.read",
                        "messages.send",
                    ],
                    "authorized_by": {"id": actor["id"]},
                    "team_id": team,
                }
            }
        )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        descriptor = {
            "port": sock.getsockname()[1],
            "customer_id": customer["customer_id"],
            "contact_id": target,
        }
        Path(sys.argv[2]).write_text(json.dumps(descriptor))
        uvicorn.Server(uvicorn.Config(create_app(), log_level="error")).run(sockets=[sock])


if __name__ == "__main__":
    main()
