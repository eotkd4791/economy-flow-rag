"""Run the S1-S5 scenarios through the real workflow on a date-fixed world in a scratch schema."""

import asyncio
import json
import logging
import time
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

import psycopg
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph.state import CompiledStateGraph
from psycopg import sql
from psycopg.conninfo import make_conninfo
from pydantic import BaseModel, ConfigDict, TypeAdapter

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import publish_document
from economy_flow_rag.documents import (
    DocumentInput,
    Instrument,
    Section,
    SourceType,
    body_of,
    normalize_url,
    sha256_hex,
)
from economy_flow_rag.domain import Evidence, HistoryMessage
from economy_flow_rag.generation import (
    GenerationError,
    GenerationQuota,
    GenerationRejected,
)
from economy_flow_rag.generation_factory import generation_model, generator_model, generator_name
from economy_flow_rag.inference import InferenceError, LocalInference
from economy_flow_rag.interfaces import DocumentEmbedder, Generator, RuntimeInference
from economy_flow_rag.issues import link_issue
from economy_flow_rag.market_context import stored_market_context
from economy_flow_rag.market_data import Bar, save_bars, save_calendar
from economy_flow_rag.models import AnswerDraft, MessageInput, Preferences
from economy_flow_rag.retrieval import bind_retriever
from economy_flow_rag.scenario_judges import (
    MARKET_BY_PROVIDER,
    ScenarioCase,
    Source,
    judge,
    passed,
)
from economy_flow_rag.settings import Settings
from economy_flow_rag.workflow import State, TurnInput, build_workflow
from economy_flow_rag.workflow_state import serialize_message, serialize_preferences

DEFAULT_WORLD = Path("tests/fixtures/economy/evaluation/scenario_world.json")
KRX_SOURCE = "https://data.krx.co.kr/"
CALL_EVENTS = frozenset({"gemini_call", "model_call"})
CALL_LOGGERS = ("economy_flow_rag.gemini", "economy_flow_rag.anthropic_model")


class WorldDocument(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_url: str
    source_type: SourceType
    provider: str
    language: str
    title: str
    publisher: str
    published_at: date
    text: str
    instruments: list[str]


class WorldIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    issue_key: str
    title: str
    occurred_on: date
    source_url: str
    instruments: list[dict[str, str]]


class WorldPrices(BaseModel):
    model_config = ConfigDict(extra="forbid")
    default_close: Decimal
    closes: dict[date, Decimal]


class WorldMarket(BaseModel):
    """Weekday KRX sessions minus holidays; each instrument is flat except on its key dates."""

    model_config = ConfigDict(extra="forbid")
    first_session: date
    last_session: date
    holidays: list[date]
    instruments: dict[str, WorldPrices]


class World(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_corpus: str
    documents: list[WorldDocument]
    issues: list[WorldIssue]
    market: WorldMarket


class ScenarioInference(DocumentEmbedder, RuntimeInference, Protocol):
    """Publishes the fixture documents and then answers the scenario queries."""


class RetrievalOnly:
    """Stands in for a generator when none is given: the turn ends after retrieval."""

    async def resolve(self, question: str, history: list[HistoryMessage]) -> str:
        return question

    async def select_events(self, question: str, events: dict[str, str]) -> list[str]:
        return []

    async def answer(
        self,
        question: str,
        evidence: list[Evidence],
        preferences: Preferences,
        repair: bool = False,
    ) -> AnswerDraft:
        return AnswerDraft(status="insufficient_evidence", answer="", citations=[])


class UsageMeter(logging.Handler):
    """Sums the adapters' per-call log records; a missing token count adds 0 but the call counts."""

    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.calls = self.input_tokens = self.output_tokens = 0

    def emit(self, record: logging.LogRecord) -> None:
        if record.getMessage() not in CALL_EVENTS:
            return
        self.calls += 1
        self.input_tokens += getattr(record, "input_tokens", None) or 0
        self.output_tokens += getattr(record, "output_tokens", None) or 0

    def take(self) -> dict[str, int]:
        """Return the usage since the last call and start counting again."""
        usage = {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }
        self.calls = self.input_tokens = self.output_tokens = 0
        return usage


@contextmanager
def metered() -> Iterator[UsageMeter]:
    """Capture the adapter call logs for the run; console output is unchanged.

    The adapter loggers are raised to INFO and stop propagating so the CLI's root handler
    does not print them; handler, level and propagation are restored on exit.
    """
    meter = UsageMeter()
    loggers = [logging.getLogger(name) for name in CALL_LOGGERS]
    saved = [(item.level, item.propagate) for item in loggers]
    for item in loggers:
        item.addHandler(meter)
        item.setLevel(logging.INFO)
        item.propagate = False
    try:
        yield meter
    finally:
        for item, (level, propagate) in zip(loggers, saved, strict=True):
            item.removeHandler(meter)
            item.setLevel(level)
            item.propagate = propagate


def total_usage(rows: list[dict[str, Any]]) -> dict[str, int]:
    return {
        key: sum(row["usage"][key] for row in rows)
        for key in ("calls", "input_tokens", "output_tokens")
    }


def instrument(key: str, name: str = "") -> Instrument:
    market, symbol = key.split(":")
    return Instrument.model_validate({"market": market, "symbol": symbol, "name": name})


def build_document(item: WorldDocument) -> DocumentInput:
    sections = [Section(locator="section 1", text=item.text)]
    return DocumentInput.model_validate(
        {
            **item.model_dump(exclude={"text", "instruments"}),
            "collected_at": datetime.combine(item.published_at, datetime.min.time(), tzinfo=UTC),
            "content_sha256": sha256_hex(body_of(sections)),
            "raw_sha256": sha256_hex(item.text),
            "parser_version": "scenario-fixture-1",
            "sections": sections,
            "instruments": [instrument(key) for key in item.instruments],
        }
    )


def load_world(path: Path) -> World:
    return World.model_validate_json(path.read_text())


def world_documents(world: World, path: Path) -> list[WorldDocument]:
    base = TypeAdapter(list[WorldDocument]).validate_json(
        (path.parent / world.base_corpus).read_text()
    )
    return [*base, *world.documents]


def sessions_of(market: WorldMarket) -> list[date]:
    days = (market.last_session - market.first_session).days + 1
    every = [market.first_session + timedelta(days=offset) for offset in range(days)]
    return [day for day in every if day.weekday() < 5 and day not in market.holidays]


async def seed_world(
    dsn: str, settings: Settings, inference: ScenarioInference, world: World, path: Path
) -> dict[str, Source]:
    """Publish the documents, link the configured issues and store bars; return URL facts."""
    versions: dict[str, str] = {}
    sources: dict[str, Source] = {}
    for item in world_documents(world, path):
        document = build_document(item)
        published = await publish_document(dsn, inference, document)
        versions[document.source_url] = published.version_id
        sources[document.source_url] = Source(
            document.source_type, MARKET_BY_PROVIDER.get(document.provider)
        )
    for issue in world.issues:
        await link_issue(
            dsn,
            issue_key=issue.issue_key,
            occurred_on=issue.occurred_on,
            title=issue.title,
            origin="config",
            version_id=versions[normalize_url(issue.source_url)],
            instruments=[
                instrument(item["key"], item.get("name", "")) for item in issue.instruments
            ],
        )
    sessions = sessions_of(world.market)
    provider = settings.market_provider_krx
    bars = [
        Bar(
            instrument_key=key,
            provider=provider,
            session_date=day,
            open=close,
            high=close,
            low=close,
            close=close,
            currency="KRW",
            source_url=KRX_SOURCE,
        )
        for key, prices in world.market.instruments.items()
        for day in sessions
        for close in [prices.closes.get(day, prices.default_close)]
    ]
    await save_bars(dsn, bars)
    await save_calendar(
        dsn, provider, "KRX", world.market.first_session, world.market.last_session, sessions
    )
    return sources


@asynccontextmanager
async def scratch_schema(base: str) -> AsyncIterator[tuple[str, str]]:
    """A throwaway schema in the configured database, dropped on exit even after a failure."""
    name = "scenario_" + uuid4().hex
    async with await psycopg.AsyncConnection.connect(base, autocommit=True) as connection:
        await connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(name)))
    try:
        yield name, make_conninfo(base, options=f"-c search_path={name},public")
    finally:
        async with await psycopg.AsyncConnection.connect(base, autocommit=True) as connection:
            await connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(name)))


Graph = CompiledStateGraph[State, None, TurnInput, State]


async def run_case(graph: Graph, case: ScenarioCase) -> list[dict[str, Any]]:
    """Every turn of the case on one thread, with the retrieved URLs and the response."""
    config: RunnableConfig = {"configurable": {"thread_id": str(uuid4())}}
    turns: list[dict[str, Any]] = []
    for turn in case.turns:
        message = MessageInput(request_id=uuid4(), **turn.model_dump(exclude_none=True))
        started = time.monotonic()
        result = await graph.ainvoke(
            {
                "question": message.question,
                "as_of": case.as_of.isoformat(),
                "message": serialize_message(message),
                "preferences": serialize_preferences(Preferences()),
            },
            config,
            durability="sync",
        )
        response: dict[str, Any] = dict(result["response"])
        turns.append(
            {
                "question": message.question,
                "retrieved_urls": [item["source_url"] for item in result["evidence"]],
                "response": response,
                "duration_ms": round((time.monotonic() - started) * 1000),
            }
        )
    return turns


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """`cases` counts judged cases only; a case that errored is counted in `errors` instead."""
    scenarios = sorted({row["scenario"] for row in rows})
    cases = Counter(row["scenario"] for row in rows if row["status"] == "measured")
    wins = Counter(row["scenario"] for row in rows if row["passed"])
    errors = Counter(row["scenario"] for row in rows if row["status"] == "error")
    return {
        "by_scenario": {
            name: {"passed": wins[name], "cases": cases[name], "errors": errors[name]}
            for name in scenarios
        },
        "passed": sum(wins.values()),
        "cases": sum(cases.values()),
        "errors": sum(errors.values()),
    }


def measurement_status(rows: list[dict[str, Any]], judged: bool) -> str:
    measured = sum(row["status"] == "measured" for row in rows)
    errored = sum(row["status"] == "error" for row in rows)
    if not judged:
        return "retrieval_only" if measured else "not_measured"
    if measured == len(rows):
        return "measured"
    return "partial" if measured or errored else "not_measured"


async def evaluate_scenarios(
    settings: Settings,
    fixture: Path,
    output: Path,
    generator: Generator | None = None,
    world: Path = DEFAULT_WORLD,
    search_inference: ScenarioInference | None = None,
    pause: float = 5.0,
) -> dict[str, Any]:
    """Judge each case with code; without a generator only retrieval runs and nothing is judged.

    A quota limit, a rejected key or a missing model server stops the run and marks the
    unfinished cases not_measured. A failed case is never reported as an answer. A given
    `search_inference` stays open; only the one created here is closed.
    """
    cases = TypeAdapter(list[ScenarioCase]).validate_json(fixture.read_text())
    loaded = load_world(world)
    inference = search_inference or LocalInference(settings)
    rows: list[dict[str, Any]] = []
    stopped: str | None = None
    schema = ""

    def write(extra: dict[str, Any]) -> None:
        output.parent.mkdir(parents=True, exist_ok=True)
        payload = {**extra, "results": rows}
        output.write_text(json.dumps(payload, ensure_ascii=False, indent=2))

    with metered() as meter:
        try:
            async with scratch_schema(settings.database_url) as (schema, dsn):
                scoped = settings.model_copy(update={"database_url": dsn})
                await migrate(dsn)
                async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
                    await saver.setup()
                    sources = await seed_world(dsn, scoped, inference, loaded, world)
                    graph = build_workflow(
                        generator or RetrievalOnly(),
                        bind_retriever(dsn, inference),
                        saver,
                        stored_market_context(scoped),
                    )
                    for case in cases:
                        row: dict[str, Any] = {
                            "id": case.id,
                            "scenario": case.scenario,
                            "as_of": case.as_of.isoformat(),
                            "known_gap": case.known_gap,
                        }
                        try:
                            turns = await run_case(graph, case)
                        except (GenerationQuota, GenerationRejected):
                            raise
                        except GenerationError as error:
                            row.update(status="error", passed=False, reason=str(error))
                        else:
                            verdicts = (
                                judge(case, turns[-1]["response"], sources) if generator else None
                            )
                            retrieved = turns[-1]["retrieved_urls"]
                            row.update(
                                status="measured",
                                judges=verdicts,
                                passed=passed(verdicts) if verdicts else None,
                                expected_urls_retrieved=None
                                if generator
                                else {url: url in retrieved for url in case.expected_source_urls},
                                turns=turns,
                            )
                        row["usage"] = meter.take()
                        rows.append(row)
                        write({"complete": False, "schema": schema})
                        if generator:
                            await asyncio.sleep(pause)
        except (GenerationQuota, GenerationRejected, InferenceError) as error:
            stopped = f"{type(error).__name__}: {error}"
        finally:
            if search_inference is None:
                await inference.aclose()
    unattributed = meter.take()
    for case in cases[len(rows) :]:
        rows.append(
            {
                "id": case.id,
                "scenario": case.scenario,
                "status": "not_measured",
                "passed": None,
                "reason": stopped,
                "usage": unattributed,
            }
        )
        unattributed = {"calls": 0, "input_tokens": 0, "output_tokens": 0}
    judged = generator is not None
    write(
        {
            "complete": stopped is None,
            "measurement_status": measurement_status(rows, judged),
            "reason": stopped,
            "schema": schema,
            "schema_dropped": True,
            "embedding_model": inference.fingerprint,
            "generator": generator_name(generator),
            "gemini_model": generator_model(settings, generator),
            "generation_model": generation_model(settings, generator),
            "summary": summarize(rows) if judged else None,
            "usage": total_usage(rows),
        }
    )
    return json.loads(output.read_text())
