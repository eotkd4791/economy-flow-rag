import httpx
from test_api import ALICE

from economy_flow_rag.api import create_app
from economy_flow_rag.settings import Settings

CSP = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"


async def test_index_and_assets_are_served_with_security_headers() -> None:
    app = create_app(Settings(auth_tokens={ALICE: "alice"}))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        page = await client.get("/")
        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert page.headers["content-security-policy"] == CSP
        assert page.headers["x-content-type-options"] == "nosniff"
        assert "<script" not in page.text.replace('<script src="/static/app.js"', "")
        for asset in ("app.js", "app.css"):
            response = await client.get(f"/static/{asset}")
            assert response.status_code == 200, asset


async def test_static_serves_only_assets_not_the_page() -> None:
    app = create_app(Settings(auth_tokens={ALICE: "alice"}))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for path in ("/static/index.html", "/static/", "/static/../index.html"):
            response = await client.get(path)
            assert response.status_code == 404, path
