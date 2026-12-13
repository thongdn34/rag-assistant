"""Outbound messages: the bot posts activities to the conversation's `serviceUrl` with its own token.

The token is a standard client-credentials grant against the bot's Entra tenant; the request and activity
formats are the Teams SDK's (`ConversationActivityClient`). Tests use a fake `Connector`.
"""

import asyncio
import time
from typing import Any, Protocol
from urllib.parse import quote

import httpx
from microsoft_teams.api import ActivityParams
from microsoft_teams.api.auth.cloud_environment import PUBLIC
from microsoft_teams.api.clients.conversation.activity import ConversationActivityClient
from microsoft_teams.common.http import Client, ClientOptions
from pydantic import SecretStr

TIMEOUT_SECONDS = 15.0
_RENEW_EARLY_SECONDS = 300


class ConnectorError(Exception):
    """A message could not be sent. Carries no secret or response body."""


class Connector(Protocol):
    async def send(self, service_url: str, conversation_id: str, activity: ActivityParams) -> None: ...


class BotConnector:
    def __init__(
        self,
        app_id: str,
        app_password: SecretStr,
        tenant_id: str,
        *,
        token_transport: httpx.AsyncBaseTransport | None = None,
        http: Client | None = None,
    ) -> None:
        self._app_id = app_id
        self._password = app_password
        self._token_url = f"{PUBLIC.login_endpoint}/{tenant_id}/oauth2/v2.0/token"
        self._token_transport = token_transport
        self._token_value: str | None = None
        self._expires_at = 0.0
        self._lock = asyncio.Lock()
        self._http = http or Client(ClientOptions(timeout=TIMEOUT_SECONDS))
        self._http.token = self._token

    async def _token(self) -> str:
        async with self._lock:
            if self._token_value is not None and time.monotonic() < self._expires_at:
                return self._token_value
            async with httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=self._token_transport) as client:
                response = await client.post(
                    self._token_url,
                    data={
                        "grant_type": "client_credentials",
                        "client_id": self._app_id,
                        "client_secret": self._password.get_secret_value(),
                        "scope": PUBLIC.bot_scope,
                    },
                )
            if response.status_code != 200:
                raise ConnectorError(f"token request failed with status {response.status_code}")
            payload: dict[str, Any] = response.json()
            self._token_value = str(payload["access_token"])
            self._expires_at = time.monotonic() + int(payload["expires_in"]) - _RENEW_EARLY_SECONDS
            return self._token_value

    async def send(self, service_url: str, conversation_id: str, activity: ActivityParams) -> None:
        client = ConversationActivityClient(service_url, self._http)
        # The SDK puts the id into the path as it is: encode anything that could change the path.
        await client.create(quote(conversation_id, safe=":@;=-_."), activity)
