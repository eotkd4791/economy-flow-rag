import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Annotated, Any, cast
from uuid import UUID

import psycopg
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from starlette.responses import Response

from stock_rag.api_http import JsonFormatter, authentication_dependency, logger, register_http
from stock_rag.database import Database
from stock_rag.gemini import Gemini, GenerationTimeout
from stock_rag.inference import InferenceError, LocalInference
from stock_rag.models import Answer, MessageInput, Preferences
from stock_rag.retrieval import Evidence, retrieve
from stock_rag.settings import Settings, get_settings
from stock_rag.workflow import Generator, Retriever, State, TurnInput, build_workflow


@dataclass
class Runtime:
    db: Database
    graph: CompiledStateGraph[State, None, TurnInput, State]
    saver: AsyncPostgresSaver
    inference: LocalInference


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

    user = authentication_dependency(config)

    register_http(app)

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
