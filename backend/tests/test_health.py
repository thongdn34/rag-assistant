from httpx import ASGITransport, AsyncClient

from app.api.health import get_db_ping
from app.main import create_app
from app.mcp_main import create_app as create_mcp_app


async def _up() -> bool:
    return True


async def _down() -> bool:
    return False


async def test_api_healthz_ok() -> None:
    app = create_app()
    app.dependency_overrides[get_db_ping] = lambda: _up
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_api_healthz_db_down() -> None:
    app = create_app()
    app.dependency_overrides[get_db_ping] = lambda: _down
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/healthz")
    assert response.status_code == 503


async def test_mcp_healthz_ok() -> None:
    async with AsyncClient(transport=ASGITransport(app=create_mcp_app()), base_url="http://test") as client:
        response = await client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
