import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from economy_flow_rag.collection_policy import PolicySkip
from economy_flow_rag.policy_transport import Fetched
from economy_flow_rag.sources import SeriesResult, SourceError, macro_document
from economy_flow_rag.sources.ecos import EcosSeries, collect_ecos, parse_rows, period

FIXTURES = Path(__file__).parent / "fixtures/economy/ecos"
CATALOG = [
    EcosSeries.model_validate(item) for item in json.loads((FIXTURES / "catalog.json").read_text())
]


async def test_four_areas_with_units_periods_and_release_dates() -> None:
    rows = json.loads((FIXTURES / "rows.json").read_text())

    async def fetch(url: str) -> Fetched:
        found = next(value for code, value in rows.items() if f"/{code}/" in url)
        body = {"StatisticSearch": {"list_total_count": len(found), "row": found}}
        return Fetched(url, json.dumps(body).encode(), "")

    rate, price, exchange, housing = await collect_ecos(
        fetch, "KEY", CATALOG, date(2025, 10, 1), date(2026, 2, 28)
    )
    assert {item.area for item in CATALOG} == {
        "interest_rate",
        "price",
        "exchange_rate",
        "housing",
    }
    assert rate.skipped == 1 and len(rate.observations) == 1
    assert rate.observations[0].released_at == date(2026, 2, 2)
    assert rate.observations[0].period_end == date(2026, 1, 31)
    assert price.observations[0].missing_reason == "not_provided"
    assert exchange.observations[0].value == Decimal("1448.2")
    assert housing.observations[0].period_start == date(2025, 10, 1)
    assert (rate.series.unit, rate.series.frequency) == ("연%", "M")
    document = macro_document(exchange, "한국은행", "ko")
    assert document and "1448.2" in document.body and "KEY" not in document.source_url


def test_empty_quota_and_error_results() -> None:
    assert parse_rows(b'{"RESULT": {"CODE": "INFO-200"}}') == ([], 0)
    with pytest.raises(PolicySkip):
        parse_rows(b'{"RESULT": {"CODE": "ERROR-602"}}')
    with pytest.raises(SourceError):
        parse_rows(b'{"RESULT": {"CODE": "INFO-100"}}')


def daily(releases: object) -> EcosSeries:
    return EcosSeries.model_validate(
        {
            "area": "exchange_rate",
            "stat_code": "FX",
            "item_code": "F",
            "cycle": "D",
            "title": "원/달러",
            "unit": "원",
            "releases": releases,
        }
    )


async def collect_daily(releases: object) -> SeriesResult:
    rows = [
        {"TIME": "20260105", "DATA_VALUE": "1,448.2"},
        {"TIME": "20260106", "DATA_VALUE": "1,450.0"},
    ]

    async def fetch(url: str) -> Fetched:
        body = {"StatisticSearch": {"list_total_count": len(rows), "row": rows}}
        return Fetched(url, json.dumps(body).encode(), "")

    (result,) = await collect_ecos(
        fetch, "KEY", [daily(releases)], date(2026, 1, 1), date(2026, 1, 31)
    )
    return result


async def test_same_day_series_releases_each_day_on_its_own_date() -> None:
    result = await collect_daily("same_day")
    assert result.skipped == 0
    assert [(item.period_end, item.released_at, item.value) for item in result.observations] == [
        (date(2026, 1, 5), date(2026, 1, 5), Decimal("1448.2")),
        (date(2026, 1, 6), date(2026, 1, 6), Decimal("1450.0")),
    ]


async def test_listed_daily_releases_still_skip_unlisted_days() -> None:
    result = await collect_daily({"20260105": "2026-01-06"})
    assert result.skipped == 1
    assert [(item.period_end, item.released_at) for item in result.observations] == [
        (date(2026, 1, 5), date(2026, 1, 6))
    ]


async def test_unlisted_days_inside_the_listed_range_are_not_unverified() -> None:
    result = await collect_daily({"20260105": "2026-01-05", "20260107": "2026-01-07"})
    assert result.skipped == 0
    assert [item.period_end for item in result.observations] == [date(2026, 1, 5)]


def test_same_day_release_needs_a_daily_cycle() -> None:
    with pytest.raises(ValueError, match="same_day"):
        EcosSeries.model_validate(
            {
                "area": "price",
                "stat_code": "P",
                "item_code": "0",
                "cycle": "M",
                "title": "CPI",
                "unit": "2020=100",
                "releases": "same_day",
            }
        )


def test_shipped_catalog_dates_each_series_by_its_own_rule() -> None:
    raw = json.loads((Path(__file__).parents[1] / "data/sources.json").read_text())
    rate, price, exchange = (EcosSeries.model_validate(item) for item in raw["ecos"]["series"])
    assert isinstance(rate.releases, dict) and isinstance(price.releases, dict)
    assert all(time == day.strftime("%Y%m%d") for time, day in rate.releases.items())
    assert all(day >= period(time, "M")[1] for time, day in price.releases.items())
    assert exchange.releases == "same_day"
