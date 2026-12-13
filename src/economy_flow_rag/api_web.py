from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from economy_flow_rag.api_http import (
    SESSION_COOKIE,
    AuthenticationError,
    require_same_origin,
    session_value,
    user_for_token,
)
from economy_flow_rag.settings import Settings

WEB_DIR = Path(__file__).parent / "web"
PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
}


class SessionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str


def register_web(app: FastAPI, config: Settings) -> None:
    @app.get("/", include_in_schema=False)
    async def index() -> FileResponse:
        return FileResponse(WEB_DIR / "index.html", headers=PAGE_HEADERS)

    app.mount("/static", StaticFiles(directory=WEB_DIR / "static"), name="static")

    @app.post("/session", status_code=204, include_in_schema=False)
    async def create_session(body: SessionInput, request: Request) -> Response:
        require_same_origin(request)
        if not user_for_token(config, body.token):
            raise AuthenticationError("Authentication required")
        response = Response(status_code=204)
        response.set_cookie(
            SESSION_COOKIE,
            session_value(body.token),
            path="/",
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return response

    @app.delete("/session", status_code=204, include_in_schema=False)
    async def delete_session(request: Request) -> Response:
        require_same_origin(request)
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict")
        return response
