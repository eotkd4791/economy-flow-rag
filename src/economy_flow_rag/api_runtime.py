import logging
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from typing import cast

from fastapi import FastAPI, Request
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph

from economy_flow_rag.api_http import JsonFormatter, logger
from economy_flow_rag.database import Database
from economy_flow_rag.domain import Evidence
from economy_flow_rag.gemini import Gemini
from economy_flow_rag.inference import LocalInference
from economy_flow_rag.interfaces import Generator, MarketContext, Retriever, RuntimeInference
from economy_flow_rag.market_context import stored_market_context
from economy_flow_rag.models import MessageInput
from economy_flow_rag.retrieval import retrieve
from economy_flow_rag.settings import Settings
from economy_flow_rag.workflow import State, TurnInput, build_workflow


@dataclass
class Runtime:
    db: Database
    graph: CompiledStateGraph[State, None, TurnInput, State]
    saver: AsyncPostgresSaver
    inference: RuntimeInference


def create_lifespan(
    config: Settings,
    generator: Generator | None,
    inference: RuntimeInference | None,
    retriever: Retriever | None,
    market_context: MarketContext | None = None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:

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
                list(message.source_types) if message.source_types else None,
                message.instrument,
            )

        try:
            async with AsyncPostgresSaver.from_conn_string(config.database_url) as saver:
                app.state.runtime = Runtime(
                    Database(config.database_url),
                    build_workflow(
                        selected_generator,
                        retriever or search,
                        saver,
                        market_context or stored_market_context(config),
                    ),
                    saver,
                    local,
                )
                yield
        finally:
            await local.aclose()
            if gemini:
                await gemini.aclose()
            logger.removeHandler(handler)

    return lifespan


def runtime(request: Request) -> Runtime:
    return cast(Runtime, request.app.state.runtime)
