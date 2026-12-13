from fastapi import FastAPI

from economy_flow_rag.api_http import register_http
from economy_flow_rag.api_routes import register_routes
from economy_flow_rag.api_runtime import create_lifespan
from economy_flow_rag.api_web import register_web
from economy_flow_rag.interfaces import Generator, MarketContext, Retriever, RuntimeInference
from economy_flow_rag.settings import Settings, get_settings


def create_app(
    settings: Settings | None = None,
    generator: Generator | None = None,
    inference: RuntimeInference | None = None,
    retriever: Retriever | None = None,
    *,
    market_context: MarketContext | None = None,
) -> FastAPI:
    config = settings or get_settings()

    app = FastAPI(
        title="Economy Flow RAG",
        version="0.1.0",
        lifespan=create_lifespan(config, generator, inference, retriever, market_context),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    register_http(app)
    register_routes(app, config)
    register_web(app, config)
    return app
