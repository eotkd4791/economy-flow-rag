from datetime import date
from typing import Any

import psycopg
import pytest
from pydantic import ValidationError

from economy_flow_rag.database import migrate
from economy_flow_rag.market_data import Observation, Series, save_observations

SERIES = Series(
    provider="fred",
    series_key="CPIAUCSL",
    title="Consumer Price Index",
    unit="Index 1982-1984=100",
    frequency="M",
    source_url="https://fred.stlouisfed.org/series/CPIAUCSL",
)


def observation(**changes: Any) -> Observation:
    values: dict[str, Any] = {
        "period_start": date(2026, 1, 1),
        "period_end": date(2026, 1, 31),
        "released_at": date(2026, 2, 11),
        "value": "325.1",
        "vintage_key": "2026-02-11",
    }
    values.update(changes)
    return Observation.model_validate(values)


@pytest.mark.parametrize(
    "changes",
    [{"released_at": None}, {"value": None}, {"missing_reason": "x"}],
)
def test_release_date_and_value_or_reason_are_required(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        observation(**changes)


async def test_revisions_append_and_reruns_do_not_duplicate(empty_schema: str) -> None:
    await migrate(empty_schema)
    missing = observation(
        period_start=date(2025, 12, 1),
        period_end=date(2025, 12, 31),
        value=None,
        missing_reason="not_published",
    )
    assert await save_observations(empty_schema, SERIES, [observation(), missing]) == 2
    assert await save_observations(empty_schema, SERIES, [observation(), missing]) == 0
    revised = observation(value="325.3", released_at=date(2026, 3, 11), vintage_key="2026-03-11")
    assert await save_observations(empty_schema, SERIES, [revised]) == 1
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute("SELECT count(*), count(value) FROM macro_observations")
        assert await cursor.fetchone() == (3, 2)
