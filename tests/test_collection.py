import json
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pandas
import psycopg
import pytest
from economy import FakeModels
from pydantic import ValidationError

from economy_flow_rag.collection import CollectionBusy, CollectionConfig, Collector
from economy_flow_rag.database import migrate
from economy_flow_rag.policy_transport import Fetched, PolicyTransport
from economy_flow_rag.settings import Settings
from economy_flow_rag.sources.ecos import EcosSeries

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests/fixtures/economy"
SHIPPED = json.loads((ROOT / "data/sources.json").read_text())


ISSUE = {"issue_key": "config:1", "occurred_on": "2026-01-15", "title": "t", "instruments": []}


def reviewed_config() -> CollectionConfig:
    """The shipped config with terms marked reviewed, for offline runs only."""
    raw = json.loads(json.dumps(SHIPPED).replace('"unverified"', '"allowed"'))
    return CollectionConfig.model_validate(raw)


def settings(dsn: str, **keys: str) -> Settings:
    values = {
        "dart_api_key": "",
        "ecos_api_key": "",
        "fred_api_key": "",
        "sec_user_agent": "",
        **keys,
    }
    return Settings.model_validate({"database_url": dsn, **values})


def respond(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/robots.txt":
        return httpx.Response(404)
    host, path = request.url.host, request.url.path
    if host == "api.stlouisfed.org":
        name = {
            "/fred/series": "series.json",
            "/fred/series/release": "release.json",
            "/fred/release/dates": "release_dates.json",
            "/fred/series/observations": "observations.json",
        }[path]
        return httpx.Response(200, content=(FIXTURES / "fred" / name).read_bytes())
    if host == "www.federalreserve.gov":
        return httpx.Response(500)
    name = path.rsplit("/", 1)[1]
    if host in ("data.sec.gov", "www.sec.gov"):
        local = FIXTURES / "edgar" / (name if name.endswith(".json") else "filing.htm")
        if "1045810" in name:
            return httpx.Response(
                200, json={"name": "NVIDIA", "filings": {"recent": EMPTY, "files": []}}
            )
        return httpx.Response(200, content=local.read_bytes())
    return httpx.Response(200, content=b"<html></html>")


EMPTY = {"accessionNumber": [], "filingDate": [], "form": [], "primaryDocument": []}


def download(symbol: str, start: date, end: date) -> object:
    return pandas.read_csv(FIXTURES / "market_us/yfinance.csv", index_col="date", parse_dates=True)


def collector(
    dsn: str,
    today: date = date(2026, 1, 31),
    handler: Callable[[httpx.Request], httpx.Response] = respond,
    **keys: str,
) -> Collector:
    async def no_sleep(seconds: float) -> None:
        return None

    transport = PolicyTransport(
        httpx.AsyncClient(transport=httpx.MockTransport(handler)), sleep=no_sleep
    )
    config = reviewed_config()
    config.prices = [item for item in config.prices if item.provider == "yfinance"]
    return Collector(
        settings(dsn, **keys),
        config,
        FakeModels(),
        transport,
        download=download,
        today=lambda: today,
    )


def test_shipped_config_allows_only_reviewed_sources_and_rejects_blocked_domains() -> None:
    config = CollectionConfig.model_validate(SHIPPED)
    reviewed = [
        config.dart,
        config.edgar,
        config.ecos,
        config.fred,
        config.central_banks[0],
        *config.prices,
    ]
    assert all(item.policy.terms == "allowed" for item in reviewed)
    rest = config.central_banks[1:]
    assert all(item.policy.terms == "unverified" for item in rest)
    exempt = [item.provider for item in config.prices if item.policy.robots == "ignore"]
    assert exempt == ["yfinance"]
    blocked = json.loads(json.dumps(SHIPPED))
    blocked["edgar"]["policy"]["allowed_hosts"] = ["seekingalpha.com"]
    with pytest.raises(ValidationError, match="manual"):
        CollectionConfig.model_validate(blocked)


async def test_one_failure_does_not_stop_other_sources(empty_schema: str) -> None:
    await migrate(empty_schema)
    run = collector(empty_schema, fred_api_key="k", sec_user_agent="study me@example.org")
    run.config.central_banks = run.config.central_banks[:1]
    outcomes = {item.source_id: item for item in await run.run()}
    assert (outcomes["dart"].status, outcomes["dart"].reason) == ("skip", "missing_key")
    assert outcomes["ecos"].reason == "missing_key"
    assert (outcomes["fed"].status, outcomes["fed"].reason) == ("skip", "http_500")
    assert outcomes["fred"].status == "success" and outcomes["fred"].created > 0
    assert outcomes["edgar"].status == "success" and outcomes["edgar"].created == 1
    assert outcomes["prices-yfinance"].status == "success"
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute("SELECT source_id FROM collection_cursors ORDER BY 1")
        assert [row[0] for row in await cursor.fetchall()] == [
            "edgar",
            "fred",
            "prices-yfinance",
        ]
        cursor = await connection.execute("SELECT origin FROM issues")
        assert await cursor.fetchall() == [("disclosure",)]
    again = {item.source_id: item for item in await run.run()}
    assert again["prices-yfinance"].created == 0


async def test_broken_payload_fails_only_that_source(empty_schema: str) -> None:
    await migrate(empty_schema)
    run = collector(empty_schema, dart_api_key="k", fred_api_key="k")
    outcomes = {item.source_id: item for item in await run.run(until=date(2026, 1, 31))}
    assert outcomes["dart"].status == "failed" and outcomes["fred"].status == "success"


async def test_overlapping_runs_are_refused(empty_schema: str) -> None:
    await migrate(empty_schema)
    async with await psycopg.AsyncConnection.connect(empty_schema, autocommit=True) as holder:
        await holder.execute("SELECT pg_advisory_lock(190832)")
        with pytest.raises(CollectionBusy):
            await collector(empty_schema).run()


async def test_later_runs_still_ask_for_older_macro_periods(empty_schema: str) -> None:
    await migrate(empty_schema)
    run = collector(empty_schema, fred_api_key="k")
    asked: list[str] = []
    original = run.transport.fetch

    async def fetch(url: str, *args: Any, **kwargs: Any) -> Fetched:
        asked.append(url)
        return await original(url, *args, **kwargs)

    run.transport.fetch = fetch
    for _ in range(2):
        await run.run(until=date(2026, 3, 1), only="fred")
    starts = [url for url in asked if "observation_start=" in url]
    assert starts and all("observation_start=2024-03-01" in url for url in starts)


async def cursors(dsn: str) -> list[tuple[str, date]]:
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT source_id, (last_success_at AT TIME ZONE 'Asia/Seoul')::date "
            "FROM collection_cursors"
        )
        return [(row[0], row[1]) for row in await cursor.fetchall()]


async def test_explicit_windows_never_move_the_cursor(empty_schema: str) -> None:
    await migrate(empty_schema)
    run = collector(empty_schema, date(2026, 12, 11), fred_api_key="k")
    await run.run(until=date(2026, 1, 31), only="fred")
    await run.run(since=date(2026, 1, 1), only="fred")
    assert await cursors(empty_schema) == []
    await run.run(only="fred")
    assert await cursors(empty_schema) == [("fred", date(2026, 12, 11))]


async def test_benchmark_rows_without_prices_stay_trading_sessions(empty_schema: str) -> None:
    await migrate(empty_schema)
    await collector(empty_schema).run(only="prices-yfinance")
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute("SELECT session_date FROM market_sessions ORDER BY 1")
        assert [row[0].day for row in await cursor.fetchall()] == [2, 5, 6, 7]


async def test_rejected_documents_are_counted_but_do_not_hold_the_cursor(
    empty_schema: str,
) -> None:
    await migrate(empty_schema)

    def blank_filing(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".htm"):
            return httpx.Response(200, content=b"<html></html>")
        return respond(request)

    run = collector(empty_schema, handler=blank_filing, sec_user_agent="study me@example.org")
    (outcome,) = await run.run(only="edgar")
    assert (outcome.status, outcome.reason, outcome.failed) == ("failed", "rejected_documents", 1)
    assert await cursors(empty_schema) == [("edgar", date(2026, 1, 31))]


def test_a_bad_issue_url_is_rejected_when_the_config_loads() -> None:
    raw = {**SHIPPED, "issues": [{**ISSUE, "source_url": "www.bok.or.kr/a"}]}
    with pytest.raises(ValidationError, match="HTTPS"):
        CollectionConfig.model_validate(raw)


async def test_run_record_is_closed_when_issue_linking_fails(
    empty_schema: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await migrate(empty_schema)
    run = collector(empty_schema)

    async def broken() -> None:
        raise RuntimeError("link failed")

    monkeypatch.setattr(run, "_link_configured_issues", broken)
    with pytest.raises(RuntimeError):
        await run.run(only="fred")
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute(
            "SELECT status, ended_at IS NOT NULL FROM collection_runs"
        )
        assert await cursor.fetchall() == [("failed", True)]


CPI = {
    "area": "price",
    "stat_code": "901Y009",
    "item_code": "0",
    "cycle": "M",
    "title": "소비자물가지수 총지수",
    "unit": "2020=100",
    "releases": {"202610": "2026-11-02", "202611": "2026-12-02", "202612": "2026-12-05"},
}


async def collect_cpi(dsn: str, today: date, values: dict[str, str]) -> date:
    """Collect the CPI as of `today` and return the published_at of its newest version."""

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        rows = [{"TIME": time, "DATA_VALUE": value} for time, value in values.items()]
        return httpx.Response(
            200, json={"StatisticSearch": {"list_total_count": len(rows), "row": rows}}
        )

    run = collector(dsn, today, handle, ecos_api_key="k")
    run.config.ecos.series = [EcosSeries.model_validate(CPI)]
    await run.run(only="ecos")
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT published_at FROM document_versions ORDER BY current_seq DESC LIMIT 1"
        )
        row = await cursor.fetchone()
    assert row
    return row[0]


async def test_appended_macro_periods_are_dated_by_their_release(empty_schema: str) -> None:
    await migrate(empty_schema)
    first = await collect_cpi(empty_schema, date(2026, 11, 5), {"202610": "100.0"})
    second = await collect_cpi(
        empty_schema, date(2026, 12, 18), {"202610": "100.0", "202611": "100.5"}
    )
    assert (first, second) == (date(2026, 11, 2), date(2026, 12, 2))


async def test_revised_macro_values_are_dated_by_the_collection_day(empty_schema: str) -> None:
    await migrate(empty_schema)
    original = await collect_cpi(empty_schema, date(2026, 12, 3), {"202611": "100.5"})
    revised = await collect_cpi(empty_schema, date(2026, 12, 18), {"202611": "98.1"})
    later = await collect_cpi(
        empty_schema, date(2026, 12, 20), {"202611": "98.1", "202612": "98.4"}
    )
    assert (original, revised, later) == (date(2026, 12, 2), date(2026, 12, 18), date(2026, 12, 18))
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute(
            "SELECT published_at FROM document_versions ORDER BY version_no"
        )
        assert [row[0] for row in await cursor.fetchall()] == [
            date(2026, 12, 2),
            date(2026, 12, 18),
            date(2026, 12, 18),
        ]


async def test_fred_vintages_keep_their_own_release_date(empty_schema: str) -> None:
    await migrate(empty_schema)
    for _ in range(2):
        await collector(empty_schema, date(2026, 12, 11), fred_api_key="k").run(only="fred")
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute("SELECT published_at FROM document_versions")
        assert await cursor.fetchall() == [(date(2026, 2, 11),)]
