"""FRED series: metadata, release calendar and every vintage of each observation.

This product uses the FRED API but is not endorsed or certified by the
Federal Reserve Bank of St. Louis.
"""

import calendar
import json
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

from economy_flow_rag.market_data import Observation, Series
from economy_flow_rag.sources import Fetch, SeriesResult, SourceError

API = "https://api.stlouisfed.org/fred"
PAGE = 10_000


def period_end(start: date, frequency: str) -> date:
    months = {"M": 1, "Q": 3, "SA": 6, "A": 12}.get(frequency)
    if months is None:
        return start
    index = start.month - 1 + months - 1
    year, month = start.year + index // 12, index % 12 + 1
    return date(year, month, calendar.monthrange(year, month)[1])


def parse_series(raw: bytes) -> Series:
    payload: dict[str, Any] = json.loads(raw)
    if not payload.get("seriess"):
        raise SourceError("FRED series metadata is missing")
    item = payload["seriess"][0]
    return Series(
        provider="fred",
        series_key=item["id"],
        title=item["title"],
        unit=item["units"],
        frequency=item["frequency_short"],
        source_url=f"https://fred.stlouisfed.org/series/{item['id']}",
    )


def parse_observations(
    rows: list[dict[str, str]], series: Series, release_dates: set[str]
) -> SeriesResult:
    """A vintage counts only when its realtime_start is a published date of the release."""
    observations: list[Observation] = []
    skipped = 0
    for row in rows:
        released = row["realtime_start"]
        if released not in release_dates:
            skipped += 1
            continue
        start = date.fromisoformat(row["date"])
        missing = row["value"] == "."
        observations.append(
            Observation(
                period_start=start,
                period_end=period_end(start, series.frequency),
                released_at=date.fromisoformat(released),
                value=None if missing else Decimal(row["value"]),
                missing_reason="not_provided" if missing else None,
                vintage_key=released,
            )
        )
    return SeriesResult(series, observations, skipped)


async def _get(fetch: Fetch, path: str, key: str, **parameters: str | int) -> bytes:
    query = urlencode({**parameters, "api_key": key, "file_type": "json"})
    return (await fetch(f"{API}/{path}?{query}")).content


async def _pages(
    fetch: Fetch, path: str, field: str, key: str, **parameters: str | int
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    while True:
        raw = await _get(fetch, path, key, limit=PAGE, offset=len(rows), **parameters)
        payload = json.loads(raw)
        rows += payload[field]
        if not payload[field] or len(rows) >= int(payload["count"]):
            return rows


async def collect_fred(
    fetch: Fetch, key: str, series_ids: list[str], since: date, until: date
) -> list[SeriesResult]:
    results: list[SeriesResult] = []
    for series_id in series_ids:
        series = parse_series(await _get(fetch, "series", key, series_id=series_id))
        releases = json.loads(await _get(fetch, "series/release", key, series_id=series_id))
        dates = await _pages(
            fetch,
            "release/dates",
            "release_dates",
            key,
            release_id=releases["releases"][0]["id"],
        )
        rows = await _pages(
            fetch,
            "series/observations",
            "observations",
            key,
            series_id=series_id,
            observation_start=since.isoformat(),
            observation_end=until.isoformat(),
            realtime_start="1776-07-04",
            realtime_end="9999-12-31",
        )
        results.append(parse_observations(rows, series, {item["date"] for item in dates}))
    return results
