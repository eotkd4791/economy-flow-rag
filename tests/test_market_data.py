from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from economy_flow_rag.database import migrate
from economy_flow_rag.market_data import Bar, load_bars, save_bars, save_calendar


def bar(day: int = 5, **changes: Any) -> Bar:
    values: dict[str, Any] = {
        "instrument_key": "KRX:005930",
        "provider": "pykrx",
        "session_date": date(2026, 1, day),
        "open": 100,
        "high": 110,
        "low": 90,
        "close": 105,
        "volume": 1000,
        "currency": "KRW",
        "source_url": "https://data.krx.co.kr/",
    }
    values.update(changes)
    return Bar.model_validate(values)


@pytest.mark.parametrize(
    "changes", [{"close": 0}, {"close": 120}, {"low": 106}, {"volume": -1}, {"open": None}]
)
def test_invalid_prices_are_rejected(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        bar(**changes)


async def test_recollection_is_idempotent_and_revisions_are_kept(empty_schema: str) -> None:
    await migrate(empty_schema)
    assert await save_bars(empty_schema, [bar(5), bar(7)]) == 2
    assert await save_bars(empty_schema, [bar(5), bar(7)]) == 0
    assert await save_bars(empty_schema, [bar(5, close=106)]) == 1
    loaded = await load_bars(
        empty_schema, "KRX:005930", "pykrx", date(2026, 1, 1), date(2026, 1, 31)
    )
    assert sorted(loaded) == [date(2026, 1, 5), date(2026, 1, 7)]
    assert loaded[date(2026, 1, 5)].close == Decimal(106) and loaded[date(2026, 1, 5)].id
    for _ in range(2):
        await save_calendar(
            empty_schema, "pykrx", "KRX", date(2026, 1, 1), date(2026, 1, 31), list(loaded)
        )


async def test_a_value_that_returns_to_an_earlier_one_is_latest_again(empty_schema: str) -> None:
    await migrate(empty_schema)
    assert await save_bars(empty_schema, [bar(5)]) == 1
    assert await save_bars(empty_schema, [bar(5, close=106)]) == 1
    assert await save_bars(empty_schema, [bar(5)]) == 0
    loaded = await load_bars(
        empty_schema, "KRX:005930", "pykrx", date(2026, 1, 1), date(2026, 1, 31)
    )
    assert loaded[date(2026, 1, 5)].close == Decimal(105)
