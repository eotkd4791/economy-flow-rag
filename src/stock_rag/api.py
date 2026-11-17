from fastapi import FastAPI

from stock_rag.api_http import register_http
from stock_rag.api_routes import register_routes
from stock_rag.api_runtime import create_lifespan
from stock_rag.inference import LocalInference
from stock_rag.settings import Settings, get_settings
from stock_rag.workflow import Generator, Retriever


def create_app(
    settings: Settings | None = None,
    generator: Generator | None = None,
    inference: LocalInference | None = None,
    retriever: Retriever | None = None,
) -> FastAPI:
    config = settings or get_settings()

    app = FastAPI(
        title="Stock Report RAG",
        version="0.1.0",
        lifespan=create_lifespan(config, generator, inference, retriever),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    register_http(app)
    register_routes(app, config)
    return app
