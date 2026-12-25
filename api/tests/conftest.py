import os

# Tests run fully in-process against an in-memory SQLite database (nothing persistent is touched).
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
os.environ["AUTO_SEED"] = "false"
os.environ["EVAL_ENABLED"] = "true"
os.environ["SIM_SPEED"] = "60"
os.environ["PUBLIC_BASE_URL"] = "http://test"
os.environ["WEATHER_ENABLED"] = "false"
os.environ.setdefault("JWT_SECRET", "test-secret-for-pytest-only-0123456789abcdef")

import asyncio  # noqa: E402

import httpx  # noqa: E402
import pytest  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402

from app.core.db import SessionLocal, create_all  # noqa: E402
from app.main import app  # noqa: E402
from app.mcp.server import mcp  # noqa: E402
from app.services.seed import seed  # noqa: E402


@pytest.fixture(scope="session")
async def ready_app():
    await create_all()
    async with SessionLocal() as s:
        await seed(s)
    # The MCP session manager owns an anyio task group, so enter/exit it inside one dedicated task.
    started, stop = asyncio.Event(), asyncio.Event()

    async def _run():
        async with mcp.session_manager.run():
            started.set()
            await stop.wait()

    task = asyncio.create_task(_run())
    await started.wait()
    yield app
    stop.set()
    await task


def asgi_client_factory(headers=None, timeout=None, auth=None) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers=headers,
        timeout=timeout,
        auth=auth,
    )


@pytest.fixture
async def client(ready_app):
    async with asgi_client_factory() as c:
        yield c


def mcp_session(token: str):
    """Streamable-HTTP MCP transport into the in-process app, authenticated as the owner of `token`."""
    return streamable_http_client(
        "http://test/mcp", http_client=asgi_client_factory(headers={"Authorization": f"Bearer {token}"})
    )


async def mint_token(client, **profile) -> str:
    """Fresh eval user (POST /api/eval/token) with the given profile overrides; returns its bearer token."""
    body = {"diet": "nonveg", "allergens": [], "city": "Bengaluru", "budget": 1000, **profile}
    return (await client.post("/api/eval/token", json=body)).json()["token"]


@pytest.fixture
def make_user(client):
    async def _make(diet="nonveg", allergens=(), city="Bengaluru", budget=1000) -> dict:
        r = await client.post(
            "/api/eval/token",
            json={"diet": diet, "allergens": list(allergens), "city": city, "budget": budget},
        )
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['token']}"}

    return _make
