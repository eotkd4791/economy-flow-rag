from collections.abc import AsyncIterator

import httpx
from test_api import ALICE, BOB, ControlledGenerator, fixed_retriever
from test_api import configured as configured

from economy_flow_rag.api import create_app
from economy_flow_rag.inference import LocalInference
from economy_flow_rag.settings import Settings

SAME_ORIGIN = {"Origin": "http://test"}


async def session_cookie(client: httpx.AsyncClient) -> dict[str, str]:
    issued = await client.post("/session", json={"token": ALICE}, headers=SAME_ORIGIN)
    value = issued.cookies["efr_session"]
    client.cookies.clear()
    return {"Cookie": f"efr_session={value}"}


async def web_client(
    settings: Settings, generator: ControlledGenerator | None = None, base_url: str = "http://test"
) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(
        settings,
        generator=generator or ControlledGenerator(),
        inference=LocalInference(settings),
        retriever=fixed_retriever,
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url=base_url
        ) as client:
            yield client


async def test_session_cookie_is_issued_checked_and_cleared(configured: Settings) -> None:
    async for client in web_client(configured):
        wrong = await client.post("/session", json={"token": "x" * 30}, headers=SAME_ORIGIN)
        assert wrong.status_code == 401
        assert "set-cookie" not in wrong.headers
        issued = await client.post("/session", json={"token": ALICE}, headers=SAME_ORIGIN)
        assert issued.status_code == 204
        cookie = issued.headers["set-cookie"]
        assert cookie.startswith("efr_session=")
        assert ALICE not in cookie
        assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/" in cookie
        assert "Secure" not in cookie and "Max-Age" not in cookie
        cleared = await client.delete("/session", headers=SAME_ORIGIN)
        assert cleared.status_code == 204
        assert "Max-Age=0" in cleared.headers["set-cookie"]
    async for client in web_client(configured, base_url="https://test"):
        issued = await client.post(
            "/session", json={"token": ALICE}, headers={"Origin": "https://test"}
        )
        assert "Secure" in issued.headers["set-cookie"]


async def test_cookie_authenticates_and_mutations_require_same_origin(
    configured: Settings,
) -> None:
    async for client in web_client(configured):
        cookie = await session_cookie(client)
        assert (await client.post("/threads")).status_code == 401
        assert (await client.get("/preferences", headers=cookie)).status_code == 200
        same = await client.post("/threads", headers={**cookie, "Origin": "http://test"})
        assert same.status_code == 201
        for origin in ({"Origin": "http://evil.example"}, {"Origin": "http://test:8080"}, {}):
            denied = await client.post("/threads", headers={**cookie, **origin})
            assert denied.status_code == 403, origin
            assert denied.json()["error"]["code"] == "FORBIDDEN"
        assert (
            await client.get("/preferences", headers={**cookie, "Origin": "http://evil.example"})
        ).status_code == 200
        bearer = await client.post(
            "/threads",
            headers={"Authorization": f"Bearer {ALICE}", "Origin": "http://evil.example"},
        )
        assert bearer.status_code == 201
        stale = await client.get("/preferences", headers={"Cookie": "efr_session=" + "y" * 30})
        assert stale.status_code == 401


async def test_session_cookie_does_not_carry_the_token(configured: Settings) -> None:
    async for client in web_client(configured):
        cookie = await session_cookie(client)
        value = cookie["Cookie"].removeprefix("efr_session=")
        assert value != ALICE
        as_bearer = await client.get("/preferences", headers={"Authorization": f"Bearer {value}"})
        assert as_bearer.status_code == 401
        raw = await client.get("/preferences", headers={"Cookie": f"efr_session={ALICE}"})
        assert raw.status_code == 401
        assert (await client.get("/preferences", headers=cookie)).status_code == 200
        bob = await client.post("/session", json={"token": BOB}, headers=SAME_ORIGIN)
        bob_value = bob.cookies["efr_session"]
        client.cookies.clear()
        assert bob_value != value
        assert (
            await client.get("/preferences", headers={"Cookie": f"efr_session={bob_value}"})
        ).status_code == 200


async def test_sign_in_and_sign_out_require_same_origin(configured: Settings) -> None:
    async for client in web_client(configured):
        for origin in ({"Origin": "http://evil.example"}, {"Origin": "http://test:8080"}, {}):
            denied = await client.post("/session", json={"token": ALICE}, headers=origin)
            assert denied.status_code == 403, origin
            assert denied.json()["error"]["code"] == "FORBIDDEN"
            assert "set-cookie" not in denied.headers
            denied = await client.delete("/session", headers=origin)
            assert denied.status_code == 403, origin
            assert "set-cookie" not in denied.headers
        issued = await client.post("/session", json={"token": ALICE}, headers=SAME_ORIGIN)
        assert issued.status_code == 204
        assert (await client.delete("/session", headers=SAME_ORIGIN)).status_code == 204
