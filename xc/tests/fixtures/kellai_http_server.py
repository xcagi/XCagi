"""Start a real isolated Kellai application with synthetic Chatwoot and Douyin contacts."""

import asyncio
import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn

from app.channels import config_store
from app.channels.chatwoot import ChatwootSettings
from app.main import create_app
from app.services import auth, douyin_channel, xcmax_integration
from app.services.pipeline import create_customer, save_pipeline
from app.services.tenant_context import tenant_scope


def seed_account(provider):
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
                "base_url": provider,
                "account_id": 7,
                "inbox_id": 11,
                "api_access_token": "isolated-provider",
                "webhook_secret": os.environ["TEST_WEBHOOK_SECRET"],
            },
            enabled=True,
        )
        target = ChatwootSettings.load().target(28)
        customer = create_customer({"name": "Contract recipient"})
        config_store.save(
            "douyin", {"client_key": "test-key", "client_secret": "test-secret"}, enabled=True
        )
        douyin_channel.DOUYIN_API_BASE = provider
        pairing = douyin_channel.create_oauth_url(team_id=team, user_id=actor["id"])
        grant = asyncio.run(
            douyin_channel.complete_oauth(state=pairing["state"], code="test-grant")
        )
        assert grant["authorized"] and grant["open_id"] == "isolated-sender"
        customer["channel_contacts"] = {"chatwoot": target, "douyin": "isolated-recipient"}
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
    return {"team_id": team, "customer_id": customer["customer_id"], "contact_id": target}


def main():
    provider = sys.argv[1]
    assert urlsplit(provider).hostname == "127.0.0.1"
    ready = Path(sys.argv[2])
    if len(sys.argv) == 4:
        original = json.loads(Path(sys.argv[3]).read_text())
        identity = {key: original[key] for key in ("team_id", "customer_id", "contact_id")}
    else:
        identity = seed_account(provider)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        descriptor = {"port": sock.getsockname()[1], **identity}
        staging = ready.with_suffix(".tmp")
        staging.write_text(json.dumps(descriptor))
        staging.replace(ready)
        uvicorn.Server(uvicorn.Config(create_app(), log_level="error")).run(sockets=[sock])


if __name__ == "__main__":
    main()
