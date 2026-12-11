from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas

from stock_rag.market_providers import fetch_prices

FIXTURES = Path(__file__).parent / "fixtures/economy"
TODAY = date(2026, 2, 1)


def table(name: str) -> Any:
    return pandas.read_csv(FIXTURES / name, index_col="date", parse_dates=True)


def test_pykrx_keeps_holidays_absent_and_halts_missing() -> None:
    symbols: list[str] = []

    def download(symbol: str, start: date, end: date) -> Any:
        symbols.append(symbol)
        return table("market_kr/pykrx.csv")

    prices = fetch_prices(
        "pykrx", "KRX:005930", date(2026, 1, 1), date(2026, 1, 31), download, TODAY
    )
    assert symbols == ["005930"]
    assert prices.missing == [date(2026, 1, 8)]
    assert [item.session_date.day for item in prices.bars] == [5, 6, 9, 12, 13]
    assert [item.corporate_action for item in prices.bars] == [False, False, False, True, False]
    assert prices.bars[1].close == Decimal(105) and prices.bars[1].currency == "KRW"


def test_fdr_index_and_incomplete_current_day() -> None:
    symbols: list[str] = []

    def download(symbol: str, start: date, end: date) -> Any:
        symbols.append(symbol)
        return table("market_kr/fdr.csv")

    prices = fetch_prices(
        "fdr", "INDEX:KOSPI", date(2026, 1, 1), date(2026, 1, 7), download, date(2026, 1, 6)
    )
    assert symbols == ["KS11"] and [item.session_date.day for item in prices.bars] == [5]
    later = fetch_prices("fdr", "KRX:005930", date(2026, 1, 1), date(2026, 1, 7), download, TODAY)
    assert symbols[-1] == "KRX:005930" and later.missing == [date(2026, 1, 7)]
