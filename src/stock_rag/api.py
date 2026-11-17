import asyncio
import contextvars
import hmac
import json
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any, cast
from uuid import UUID, uuid4

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from starlette.exceptions import HTTPException
from starlette.responses import Response

from stock_rag.database import ConflictError, Database, NotFoundError
from stock_rag.gemini import Gemini, GenerationError, GenerationTimeout
from stock_rag.inference import InferenceError, InferenceTimeout, LocalInference
from stock_rag.models import Answer, MessageInput, Preferences
from stock_rag.retrieval import Evidence, retrieve
from stock_rag.settings import Settings, get_settings
from stock_rag.workflow import Generator, Retriever, State, TurnInput, build_workflow

request_context: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="-")
logger = logging.getLogger("stock_rag")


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


@dataclass
class Runtime:
    db: Database
    graph: CompiledStateGraph[State, None, TurnInput, State]
    saver: AsyncPostgresSaver
    inference: LocalInference


class AuthenticationError(Exception):
    pass


def create_app(
    settings: Settings | None = None,
    generator: Generator | None = None,
    inference: LocalInference | None = None,
    retriever: Retriever | None = None,
) -> FastAPI:
    config = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if not config.auth_tokens:
            raise RuntimeError("Configure AUTH_TOKENS before starting the API")
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        local = inference or LocalInference(config)
        gemini = None if generator else Gemini(config)
        selected_generator = generator or gemini
        if selected_generator is None:
            raise RuntimeError("Generation backend is missing")

        async def search(query: str, message: MessageInput) -> list[Evidence]:
            return await retrieve(
                config.database_url,
                local,
                query,
                message.company_code,
                message.published_from,
                message.published_to,
            )

        try:
            async with AsyncPostgresSaver.from_conn_string(config.database_url) as saver:
                app.state.runtime = Runtime(
                    Database(config.database_url),
                    build_workflow(selected_generator, retriever or search, saver),
                    saver,
                    local,
                )
                yield
        finally:
            await local.aclose()
            if gemini:
                await gemini.aclose()
            logger.removeHandler(handler)

    app = FastAPI(
        title="Stock Report RAG",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def runtime(request: Request) -> Runtime:
        return cast(Runtime, request.app.state.runtime)

    def user(request: Request) -> str:
        authorization = request.headers.get("authorization", "")
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() == "bearer":
            for expected, user_id in config.auth_tokens.items():
                if hmac.compare_digest(token.encode(), expected.encode()):
                    return user_id
        raise AuthenticationError("Authentication required")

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

    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready(service: Annotated[Runtime, Depends(runtime)]) -> Response:
        try:
            async with asyncio.timeout(8):
                async with await psycopg.AsyncConnection.connect(config.database_url) as connection:
                    await connection.execute("SELECT 1 FROM threads LIMIT 1")
                if await service.inference.health():
                    return JSONResponse({"status": "ready"})
        except (psycopg.Error, InferenceError, TimeoutError):
            pass
        return JSONResponse({"status": "not_ready"}, status_code=503)

    @app.post("/threads", status_code=201)
    async def create_thread(
        user_id: Annotated[str, Depends(user)], service: Annotated[Runtime, Depends(runtime)]
    ) -> dict[str, str]:
        return {"id": await service.db.create_thread(user_id)}

    @app.get("/threads/{thread_id}")
    async def get_thread(
        thread_id: UUID,
        user_id: Annotated[str, Depends(user)],
        service: Annotated[Runtime, Depends(runtime)],
    ) -> dict[str, Any]:
        await service.db.owns(thread_id, user_id)
        snapshot = await service.graph.aget_state({"configurable": {"thread_id": str(thread_id)}})
        return {"id": str(thread_id), "history": snapshot.values.get("history", [])}

    @app.delete("/threads/{thread_id}", status_code=204)
    async def delete_thread(
        thread_id: UUID,
        user_id: Annotated[str, Depends(user)],
        service: Annotated[Runtime, Depends(runtime)],
    ) -> Response:
        async with service.db.thread_lock(thread_id, user_id):
            await service.saver.adelete_thread(str(thread_id))
            await service.db.delete_thread(str(thread_id))
        return Response(status_code=204)

    @app.post("/threads/{thread_id}/messages", response_model=Answer)
    async def message(
        thread_id: UUID,
        body: MessageInput,
        user_id: Annotated[str, Depends(user)],
        service: Annotated[Runtime, Depends(runtime)],
    ) -> dict[str, Any]:
        identifier = str(thread_id)
        async with service.db.thread_lock(identifier, user_id):
            existing = await service.db.claim_request(identifier, body)
            if existing:
                return existing
            try:
                async with asyncio.timeout(120):
                    result = await service.graph.ainvoke(
                        {
                            "question": body.question,
                            "message": body.model_dump(mode="json"),
                            "preferences": (await service.db.preferences(user_id)).model_dump(),
                        },
                        {"configurable": {"thread_id": identifier}},
                        durability="sync",
                    )
                response: dict[str, Any] = dict(result["response"])
                await service.db.complete_request(identifier, body.request_id, response)
                return response
            except TimeoutError as error:
                raise GenerationTimeout("Turn deadline exceeded") from error

    @app.get("/preferences")
    async def get_preferences(
        user_id: Annotated[str, Depends(user)], service: Annotated[Runtime, Depends(runtime)]
    ) -> Preferences:
        return await service.db.preferences(user_id)

    @app.put("/preferences")
    async def put_preferences(
        preference: Preferences,
        user_id: Annotated[str, Depends(user)],
        service: Annotated[Runtime, Depends(runtime)],
    ) -> Preferences:
        return await service.db.save_preferences(user_id, preference)

    @app.delete("/preferences", status_code=204)
    async def delete_preferences(
        user_id: Annotated[str, Depends(user)], service: Annotated[Runtime, Depends(runtime)]
    ) -> Response:
        await service.db.delete_preferences(user_id)
        return Response(status_code=204)

    return app
