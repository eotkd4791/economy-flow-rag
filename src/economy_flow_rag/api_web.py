from fastapi import FastAPI, Request
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response

from economy_flow_rag.api_http import SESSION_COOKIE, AuthenticationError, user_for_token
from economy_flow_rag.settings import Settings


class SessionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str


def register_web(app: FastAPI, config: Settings) -> None:
    @app.post("/session", status_code=204, include_in_schema=False)
    async def create_session(body: SessionInput, request: Request) -> Response:
        if not user_for_token(config, body.token):
            raise AuthenticationError("Authentication required")
        response = Response(status_code=204)
        response.set_cookie(
            SESSION_COOKIE,
            body.token,
            path="/",
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return response

    @app.delete("/session", status_code=204, include_in_schema=False)
    async def delete_session() -> Response:
        response = Response(status_code=204)
        response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="strict")
        return response
