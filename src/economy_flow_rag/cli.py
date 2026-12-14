import asyncio
import json
import logging
import secrets
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Annotated
from uuid import UUID, uuid4

import httpx
import typer
from dotenv import set_key
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from economy_flow_rag.api import create_app
from economy_flow_rag.collection import CollectionBusy, CollectionConfig, Collector, Outcome
from economy_flow_rag.collection_policy import PolicyRejected, PolicySkip
from economy_flow_rag.database import Database, migrate
from economy_flow_rag.document_ingestion import publish_document, reindex_documents
from economy_flow_rag.evaluation import evaluate
from economy_flow_rag.generation_factory import build_generator, generation_key_error
from economy_flow_rag.inference import InferenceError, LocalInference
from economy_flow_rag.models import MessageInput
from economy_flow_rag.policy_transport import PolicyTransport
from economy_flow_rag.scenario_evaluation import DEFAULT_WORLD, evaluate_scenarios
from economy_flow_rag.schedule import host_timezone, launch_agent
from economy_flow_rag.settings import Settings
from economy_flow_rag.sources import SourceError
from economy_flow_rag.sources.manual import ManualMetadata, collect_link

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
    fixture: Path = Path("data/evaluation-economy.json"),
    output: Path = Path("data/evaluation-results.json"),
    maximum: Annotated[int | None, typer.Option("--maximum", min=1)] = None,
) -> None:
    """Evaluate local retrieval; --live explicitly also calls the configured Gemini API."""
    settings = Settings()
    key_error = generation_key_error(settings)
    if live and key_error:
        raise typer.BadParameter(key_error)
    result = asyncio.run(evaluate(settings, fixture, output, live, maximum))
    display({key: value for key, value in result.items() if key != "results"})
    typer.echo(f"Detailed results: {output}")


@app.command("evaluate-scenarios")
def evaluate_scenarios_command(
    live: bool = False,
    fixture: Path = Path("data/evaluation-scenarios.json"),
    world: Path = DEFAULT_WORLD,
    output: Path = Path("data/evaluation-results-scenarios.json"),
) -> None:
    """Run the S1-S5 scenarios in a scratch schema; --live also calls Gemini and judges."""
    settings = Settings()
    key_error = generation_key_error(settings)
    if live and key_error:
        raise typer.BadParameter(key_error)

    async def run() -> dict[str, object]:
        generator = build_generator(settings) if live else None
        try:
            return await evaluate_scenarios(settings, fixture, output, generator, world)
        finally:
            if generator:
                await generator.aclose()

    result = asyncio.run(run())
    display({key: value for key, value in result.items() if key != "results"})
    typer.echo(f"Detailed results: {output}")


def collection_client(settings: Settings) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=settings.http_timeout)


def fail(message: str, code: int) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(code)


@app.command()
def collect(
    config: Path = Path("data/sources.json"),
    since: Annotated[str | None, typer.Option("--from")] = None,
    until: Annotated[str | None, typer.Option("--to")] = None,
    source: str | None = None,
    smoke: bool = False,
    maximum: Annotated[int | None, typer.Option("--maximum", min=1)] = None,
) -> None:
    """Collect every configured source once; exit 1 if any failed, 2 on a bad configuration.

    --smoke contacts the real provider and needs --source and --maximum 1.
    This product uses the FRED API but is not endorsed or certified by the
    Federal Reserve Bank of St. Louis.
    """
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        parsed = CollectionConfig.model_validate_json(config.read_text())
        window = [date.fromisoformat(value) if value else None for value in (since, until)]
    except (OSError, ValueError) as error:
        raise fail(f"Invalid configuration: {error}", 2) from None
    if source and source not in parsed.source_ids:
        raise fail(f"Unknown source; choose one of {', '.join(parsed.source_ids)}", 2)
    if smoke != (maximum is not None) or (smoke and (not source or maximum != 1)):
        raise fail("A smoke run is --source SOURCE_ID --smoke --maximum 1", 2)

    async def run() -> list[Outcome]:
        settings = Settings()
        inference = LocalInference(settings)
        try:
            async with collection_client(settings) as client:
                collector = Collector(
                    settings,
                    parsed,
                    inference,
                    PolicyTransport(client),
                    maximum=maximum,
                )
                return await collector.run(since=window[0], until=window[1], only=source)
        finally:
            await inference.aclose()

    try:
        outcomes = asyncio.run(run())
    except CollectionBusy as error:
        raise fail(str(error), 1) from None
    display(
        {
            "summary": {
                status: sum(item.status == status for item in outcomes)
                for status in ("success", "failed", "skip")
            },
            "sources": [asdict(item) for item in outcomes],
        }
    )
    if any(item.status == "failed" for item in outcomes):
        raise typer.Exit(1)


@app.command("collect-link")
def collect_link_command(
    url: Annotated[str, typer.Argument()],
    metadata: Annotated[Path, typer.Option("--metadata")],
) -> None:
    """Read exactly one user-supplied HTML page; robots.txt and access limits still apply."""
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
    try:
        parsed = ManualMetadata.model_validate_json(metadata.read_text())
    except (OSError, ValueError) as error:
        raise fail(f"Invalid metadata: {error}", 2) from None

    async def run() -> dict[str, object]:
        settings = Settings()
        inference = LocalInference(settings)
        try:
            async with collection_client(settings) as client:
                document = await collect_link(PolicyTransport(client), url, parsed)
            published = await publish_document(settings.database_url, inference, document)
            return {"status": "created" if published.created else "unchanged", "url": url}
        finally:
            await inference.aclose()

    try:
        display(asyncio.run(run()))
    except PolicyRejected as error:
        raise fail(f"Rejected: {error}", 2) from None
    except PolicySkip as skip:
        raise fail(f"Skipped: {skip.reason}", 1) from None
    except SourceError as error:
        raise fail(f"Failed: {error}", 1) from None


@app.command()
def reindex() -> None:
    """Re-embed every indexed document with its title under the current processing version."""

    async def run() -> dict[str, int]:
        settings = Settings()
        inference = LocalInference(settings)
        try:
            result = await reindex_documents(settings.database_url, inference)
            return result._asdict()
        finally:
            await inference.aclose()

    try:
        display(asyncio.run(run()))
    except InferenceError as error:
        raise fail(f"Inference unavailable: {error}", 1) from None


@app.command()
def schedule(
    output: Annotated[Path, typer.Option("--output")],
    config: Path = Path("data/sources.json"),
) -> None:
    """Write the weekday 07:00 KST launchd plist; it does not register it with launchctl."""
    try:
        content = launch_agent(Path.cwd(), config, host_timezone())
    except ValueError as error:
        raise fail(str(error), 2) from None
    output.write_bytes(content)
    typer.echo(str(output))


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
