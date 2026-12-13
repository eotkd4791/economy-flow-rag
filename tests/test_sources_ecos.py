import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from economy_flow_rag.collection_policy import PolicySkip
from economy_flow_rag.policy_transport import Fetched
from economy_flow_rag.sources import SourceError, macro_document
from economy_flow_rag.sources.ecos import EcosSeries, collect_ecos, parse_rows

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
