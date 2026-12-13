import contextvars
import hmac
import json
import logging
import time
from collections.abc import Awaitable, Callable
from uuid import uuid4

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.responses import Response

from economy_flow_rag.database import ConflictError, NotFoundError
from economy_flow_rag.gemini import GenerationError, GenerationTimeout
from economy_flow_rag.inference import InferenceError, InferenceTimeout
from economy_flow_rag.settings import Settings

request_context: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
logger = logging.getLogger("economy_flow_rag")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        result = {
            "level": record.levelname,
            "event": record.getMessage(),
            "request_id": request_context.get(),
        }
        for key in (
            "stage",
            "duration_ms",
            "input_tokens",
            "output_tokens",
            "evidence_count",
            "status_code",
        ):
            value = getattr(record, key, None)
            if value is not None:
                result[key] = value
        return json.dumps(result, ensure_ascii=False)


class AuthenticationError(Exception):
    pass


def authentication_dependency(config: Settings) -> Callable[[Request], str]:
    def user(request: Request) -> str:
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer":
            for expected, user_id in config.auth_tokens.items():
                if hmac.compare_digest(token.encode(), expected.encode()):
                    return user_id
        raise AuthenticationError("Authentication required")

    return user


def register_http(app: FastAPI) -> None:
    @app.middleware("http")
    async def request_logging(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        identifier = str(uuid4())
        token = request_context.set(identifier)
        started = time.monotonic()
        try:
            response = await call_next(request)
            response.headers["X-Request-ID"] = identifier
            logger.info(
                "http_request",
                extra={
                    "duration_ms": round((time.monotonic() - started) * 1000),
                    "status_code": response.status_code,
                },
            )
            return response
        finally:
            request_context.reset(token)

    def error_response(code: str, message: str, status: int) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": code, "message": message}, "request_id": request_context.get()},
            status_code=status,
        )

    @app.exception_handler(AuthenticationError)
    async def authentication_error(request: Request, error: AuthenticationError) -> JSONResponse:
        return error_response("UNAUTHORIZED", "Authentication required", 401)

    @app.exception_handler(NotFoundError)
    async def not_found(request: Request, error: NotFoundError) -> JSONResponse:
        return error_response("NOT_FOUND", "Thread not found", 404)

    @app.exception_handler(ConflictError)
    async def conflict(request: Request, error: ConflictError) -> JSONResponse:
        return error_response("CONFLICT", str(error), 409)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, error: RequestValidationError) -> JSONResponse:
        return error_response("INVALID_INPUT", "Request validation failed", 422)

    @app.exception_handler(InferenceError)
    @app.exception_handler(GenerationError)
    async def dependency_error(
        request: Request, error: InferenceError | GenerationError
    ) -> JSONResponse:
        status = 504 if isinstance(error, (InferenceTimeout, GenerationTimeout)) else 503
        return error_response("DEPENDENCY_UNAVAILABLE", "Model service is unavailable", status)

    @app.exception_handler(psycopg.Error)
    async def database_error(request: Request, error: psycopg.Error) -> JSONResponse:
        return error_response("DATABASE_UNAVAILABLE", "Database is unavailable", 503)

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        return error_response("HTTP_ERROR", "Request could not be completed", error.status_code)

    @app.exception_handler(Exception)
    async def unexpected_error(request: Request, error: Exception) -> JSONResponse:
        logger.error("unexpected_error", extra={"stage": type(error).__name__})
        return error_response("INTERNAL_ERROR", "Request could not be completed", 500)
