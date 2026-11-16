import asyncio
import json
import secrets
from datetime import date
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import httpx
import typer
from dotenv import set_key
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from stock_rag.api import create_app
from stock_rag.database import Database, migrate
from stock_rag.evaluation import evaluate
from stock_rag.inference import LocalInference
from stock_rag.ingestion import ingest_manifest
from stock_rag.models import MessageInput
from stock_rag.settings import Settings

app = typer.Typer(no_args_is_help=True, pretty_exceptions_enable=False)


def display(value: object) -> None:
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2, default=str))


@app.command()
def init() -> None:
    """Apply SQL migrations and initialize LangGraph checkpoint tables."""

    async def run() -> None:
        settings = Settings()
        await migrate(settings.database_url)
        async with AsyncPostgresSaver.from_conn_string(settings.database_url) as saver:
            await saver.setup()
        display({"status": "initialized"})

    asyncio.run(run())


@app.command()
def ingest(manifest: Path = Path("data/reports.json"), pdf_dir: Path = Path("data/pdfs")) -> None:
    """Download reviewed reports and atomically publish their local embeddings."""

    async def run() -> None:
        settings = Settings()
        inference = LocalInference(settings)
        try:
            display(await ingest_manifest(settings.database_url, inference, manifest, pdf_dir))
        finally:
            await inference.aclose()

    asyncio.run(run())


@app.command()
def ask(
    question: Annotated[str, typer.Argument()],
    user: str = "alice",
    thread_id: str | None = None,
    request_id: str | None = None,
    company_code: str | None = None,
    published_from: str | None = None,
    published_to: str | None = None,
) -> None:
    """Run one authenticated turn locally; reuse --thread-id for follow-up questions."""

    async def run() -> None:
        settings = Settings()
        token = next((key for key, value in settings.auth_tokens.items() if value == user), None)
        if not token:
            raise typer.BadParameter("No AUTH_TOKENS entry matches --user")
        application = create_app(settings)
        message = MessageInput(
            request_id=UUID(request_id) if request_id else uuid4(),
            question=question,
            company_code=company_code,
            published_from=date.fromisoformat(published_from) if published_from else None,
            published_to=date.fromisoformat(published_to) if published_to else None,
        )
        async with application.router.lifespan_context(application):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=application),
                base_url="http://local",
                headers={"Authorization": f"Bearer {token}"},
            ) as client:
                identifier = thread_id
                if identifier is None:
                    created = await client.post("/threads")
                    created.raise_for_status()
                    identifier = created.json()["id"]
                result = await client.post(
                    f"/threads/{identifier}/messages", json=message.model_dump(mode="json")
                )
                display(
                    {
                        "thread_id": identifier,
                        "http_status": result.status_code,
                        "response": result.json(),
                    }
                )
                if result.is_error:
                    raise typer.Exit(1)

    asyncio.run(run())


@app.command("evaluate")
def evaluate_command(
    live: bool = False,
    fixture: Path = Path("data/evaluation.json"),
    output: Path = Path("data/evaluation-results.json"),
    maximum: Annotated[int | None, typer.Option("--maximum", min=1)] = None,
) -> None:
    """Evaluate local retrieval; --live explicitly also calls the configured Gemini API."""
    settings = Settings()
    if live and not settings.gemini_api_key.get_secret_value():
        raise typer.BadParameter("Set GEMINI_API_KEY before using --live")
    result = asyncio.run(evaluate(settings, fixture, output, live, maximum))
    display({key: value for key, value in result.items() if key != "results"})
    typer.echo(f"Detailed results: {output}")


@app.command()
def recover(thread_id: str, request_id: str, user: str = "alice") -> None:
    """Recover an unresolved turn from its final checkpoint or allow an explicit retry."""

    async def run() -> None:
        settings = Settings()
        db = Database(settings.database_url)
        identifier, request = str(UUID(thread_id)), UUID(request_id)
        async with db.thread_lock(identifier, user):
            async with AsyncPostgresSaver.from_conn_string(settings.database_url) as saver:
                checkpoint = await saver.aget_tuple({"configurable": {"thread_id": identifier}})
                values = checkpoint.checkpoint["channel_values"] if checkpoint else {}
                response = (
                    values.get("response")
                    if values.get("completed_request") == str(request)
                    else None
                )
                display({"status": await db.recover_request(identifier, request, response)})

    asyncio.run(run())


@app.command()
def schema(output: Path = Path("docs/openapi.json")) -> None:
    """Export the API contract without starting services or calling models."""
    output.write_text(json.dumps(create_app(Settings()).openapi(), ensure_ascii=False, indent=2))
    typer.echo(str(output))


@app.command()
def configure() -> None:
    """Generate local access tokens without replacing an existing Gemini key."""
    path = Path(".env")
    settings = Settings()
    if not path.exists():
        path.touch(mode=0o600)
    if not settings.auth_tokens:
        tokens = {secrets.token_urlsafe(32): name for name in ("alice", "bob")}
        set_key(str(path), "AUTH_TOKENS", json.dumps(tokens))
    if not settings.local_model_api_key.get_secret_value():
        set_key(str(path), "LOCAL_MODEL_API_KEY", secrets.token_urlsafe(32))
    path.chmod(0o600)
    display({"status": "configured", "file": str(path), "secrets": "not displayed"})
