"""Locally signed Bot Framework tokens, Teams activities and a fake connector (no Microsoft tenant)."""

import json
import time
import uuid
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from microsoft_teams.api import ActivityParams

from app.teams.auth import BOT_FRAMEWORK_ISSUER, SigningKeys, TokenVerifier

APP_ID = "11111111-2222-3333-4444-555555555555"
TENANT_ID = "99999999-8888-7777-6666-555555555555"
SERVICE_URL = "https://smba.trafficmanager.net/apac/"
HOSTS = ["smba.trafficmanager.net"]
KID = "test-key-1"

PRIVATE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def jwks(kid: str = KID, endorsements: tuple[str, ...] = ("msteams",)) -> dict[str, Any]:
    jwk = json.loads(RSAAlgorithm.to_jwk(PRIVATE_KEY.public_key()))
    return {"keys": [{**jwk, "kid": kid, "use": "sig", "endorsements": list(endorsements)}]}


def verifier(document: dict[str, Any] | None = None) -> TokenVerifier:
    async def fetch() -> dict[str, Any]:
        return document or jwks()

    return TokenVerifier(APP_ID, SigningKeys(fetch), HOSTS)


def token(
    *,
    key: rsa.RSAPrivateKey = PRIVATE_KEY,
    kid: str = KID,
    algorithm: str = "RS256",
    drop: tuple[str, ...] = (),
    **claims: Any,
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": BOT_FRAMEWORK_ISSUER,
        "aud": APP_ID,
        "iat": now,
        "nbf": now,
        "exp": now + 3600,
        "serviceurl": SERVICE_URL,
        **claims,
    }
    for name in drop:
        payload.pop(name)
    return jwt.encode(payload, key, algorithm=algorithm, headers={"kid": kid})


def bearer(**kwargs: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {token(**kwargs)}"}


def activity(
    sender: str,
    conversation_id: str,
    *,
    conversation_type: str = "personal",
    tenant_id: str = TENANT_ID,
    **fields: Any,
) -> dict[str, Any]:
    return {
        "type": "message",
        "id": str(uuid.uuid4()),
        "channelId": "msteams",
        "serviceUrl": SERVICE_URL,
        "from": {"id": f"29:{sender}", "name": "Someone", "aadObjectId": sender},
        "recipient": {"id": f"28:{APP_ID}", "name": "MHC Trợ lý"},
        "conversation": {"id": conversation_id, "conversationType": conversation_type, "tenantId": tenant_id},
        "channelData": {"tenant": {"id": tenant_id}},
        **fields,
    }


def card_action(sender: str, conversation_id: str, verb: str, data: dict[str, Any]) -> dict[str, Any]:
    return activity(
        sender,
        conversation_id,
        type="invoke",
        name="adaptiveCard/action",
        value={"action": {"type": "Action.Execute", "verb": verb, "data": data}, "trigger": "manual"},
    )


def search(sender: str, query: str, command: str = "searchDocuments") -> dict[str, Any]:
    return activity(
        sender,
        f"a:{uuid.uuid4().hex}",
        type="invoke",
        name="composeExtension/query",
        value={
            "commandId": command,
            "parameters": [{"name": "query", "value": query}],
            "queryOptions": {"skip": 0, "count": 25},
        },
    )


class FakeConnector:
    """Records what the bot would post, as the JSON the SDK would send."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, Any]]] = []

    async def send(self, service_url: str, conversation_id: str, activity: ActivityParams) -> None:
        payload = activity.model_dump(mode="json", by_alias=True, exclude_none=True)
        self.sent.append((service_url, conversation_id, payload))

    def messages(self, conversation_id: str) -> list[dict[str, Any]]:
        return [a for _, conv, a in self.sent if conv == conversation_id and a["type"] == "message"]

    def texts(self, conversation_id: str) -> list[str]:
        return [a["text"] for a in self.messages(conversation_id) if a.get("text")]

    def cards(self, conversation_id: str) -> list[dict[str, Any]]:
        return [
            attachment["content"]
            for a in self.messages(conversation_id)
            for attachment in a.get("attachments") or []
        ]


def card_text(card: dict[str, Any]) -> str:
    return "\n".join(
        inline["text"] for block in card["body"] if "inlines" in block for inline in block["inlines"]
    )
