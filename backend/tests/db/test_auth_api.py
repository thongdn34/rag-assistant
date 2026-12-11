import uuid

from fastapi import Depends
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_role
from app.core.security import create_service_token, create_user_token
from app.models import AuditLog
from tests.factories import make_ctx


async def _login(client: AsyncClient, username: str) -> str:
    response = await client.post("/auth/demo-login", json={"username": username})
    assert response.status_code == 200, response.text
    return response.json()["token"]


async def test_demo_login_and_me(client: AsyncClient, session: AsyncSession) -> None:
    response = await client.post("/auth/demo-login", json={"username": "an.nguyen"})
    assert response.status_code == 200
    body = response.json()
    assert body["user"] == {
        "id": body["user"]["id"],
        "username": "an.nguyen",
        "full_name": "Nguyễn Văn An",
        "role": "engineer",
        "department_code": "construction",
        "project_codes": ["MHC-A"],
        "acl_groups": ["all-staff", "project-MHC-A"],
    }

    me = await client.get("/me", headers={"Authorization": f"Bearer {body['token']}"})
    assert me.status_code == 200
    assert me.json() == body["user"]

    login_rows = (
        (
            await session.execute(
                select(AuditLog).where(
                    AuditLog.event == "login", AuditLog.user_id == uuid.UUID(body["user"]["id"])
                )
            )
        )
        .scalars()
        .all()
    )
    assert login_rows
    assert all(row.source == "api" and row.role == "engineer" for row in login_rows)


async def test_demo_login_unknown_user_is_404(client: AsyncClient) -> None:
    response = await client.post("/auth/demo-login", json={"username": "khong.ton.tai"})
    assert response.status_code == 404
    response = await client.post("/auth/demo-login", json={"username": ""})
    assert response.status_code == 422


async def test_me_requires_valid_user_token(client: AsyncClient) -> None:
    assert (await client.get("/me")).status_code == 401
    assert (await client.get("/me", headers={"Authorization": "Bearer garbage"})).status_code == 401
    assert (await client.get("/me", headers={"Authorization": "Basic Zm9vOmJhcg=="})).status_code == 401

    ctx = make_ctx("admin")
    service = create_service_token(ctx, uuid.uuid4())
    response = await client.get("/me", headers={"Authorization": f"Bearer {service}"})
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"

    # Well-formed token for a user that does not exist in the DB.
    ghost = create_user_token(ctx)
    assert (await client.get("/me", headers={"Authorization": f"Bearer {ghost}"})).status_code == 401


async def test_require_role(client: AsyncClient) -> None:
    app = client._transport.app  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportPrivateUsage]

    @app.get("/_test/admin-only", dependencies=[Depends(require_role("admin"))])  # pyright: ignore[reportUnknownMemberType, reportUntypedFunctionDecorator]
    async def _admin_only() -> dict[str, bool]:  # pyright: ignore[reportUnusedFunction]
        return {"ok": True}

    url = "/_test/admin-only"
    engineer = await _login(client, "an.nguyen")
    hr = await _login(client, "lan.tran")
    admin = await _login(client, "minh.le")
    assert (await client.get(url)).status_code == 401
    assert (await client.get(url, headers={"Authorization": f"Bearer {engineer}"})).status_code == 403
    assert (await client.get(url, headers={"Authorization": f"Bearer {hr}"})).status_code == 403
    response = await client.get(url, headers={"Authorization": f"Bearer {admin}"})
    assert response.status_code == 200
    assert response.json() == {"ok": True}
