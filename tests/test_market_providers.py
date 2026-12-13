import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas
import pytest
import yfinance

from economy_flow_rag.market_providers import fetch_prices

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


def test_yfinance_requests_unadjusted_history(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, Any]]] = []

    class Ticker:
        def __init__(self, symbol: str) -> None:
            self.symbol = symbol

        def history(self, **parameters: Any) -> Any:
            calls.append((self.symbol, parameters))
            return table("market_us/yfinance.csv")

    monkeypatch.setattr(yfinance, "Ticker", Ticker)
    prices = fetch_prices("yfinance", "US:BRK.B", date(2026, 1, 1), date(2026, 1, 7), today=TODAY)
    symbol, parameters = calls[0]
    assert symbol == "BRK-B"
    assert parameters["auto_adjust"] is False and parameters["end"] == TODAY + timedelta(days=1)
    assert [item.volume for item in prices.bars] == [1000000, 900000, 4000000]
    assert [item.close for item in prices.bars] == [Decimal(204), Decimal(207), Decimal(52)]
    assert [item.corporate_action for item in prices.bars] == [False, False, True]
    assert prices.missing == [date(2026, 1, 7)] and prices.bars[0].currency == "USD"
    fetch_prices("yfinance", "INDEX:SP500", date(2026, 1, 1), date(2026, 1, 7), today=TODAY)
    assert calls[-1][0] == "^GSPC"


def test_split_is_flagged_after_a_halt_and_at_the_start_of_the_window() -> None:
    def download(symbol: str, start: date, end: date) -> Any:
        frame = table("market_kr/pykrx.csv")
        frame.loc["2026-01-12", "등락률"] = 0
        return frame.loc[str(start) : str(end)].drop(pandas.Timestamp("2026-01-09"))

    prices = fetch_prices(
        "pykrx", "KRX:005930", date(2026, 1, 12), date(2026, 1, 13), download, TODAY
    )
    assert [(item.session_date.day, item.corporate_action) for item in prices.bars] == [
        (12, True),
        (13, False),
    ]


def test_prices_before_a_later_split_are_stored_unadjusted() -> None:
    def download(symbol: str, start: date, end: date) -> Any:
        return table("market_us/yfinance.csv").loc[: str(end)]

    prices = fetch_prices(
        "yfinance", "US:AAPL", date(2026, 1, 1), date(2026, 1, 5), download, TODAY
    )
    assert [(item.close, item.high) for item in prices.bars] == [(204, 205), (207, 208)]
    assert not any(item.corporate_action for item in prices.bars)


async def test_data_go_kr_pages_filters_the_exact_code_and_keeps_unadjusted_bars() -> None:
    from urllib.parse import parse_qs, urlsplit

    from economy_flow_rag.market_providers import fetch_data_go_kr
    from economy_flow_rag.policy_transport import Fetched

    def row(day: str, code: str, close: str, change: str) -> dict[str, str]:
        prices = {"mkp": close, "hipr": close, "lopr": close, "clpr": close}
        return {"basDt": day, "srtnCd": code, "trqu": "10", "fltRt": change, **prices}

    pages = {
        "1": [row("20260106", "005930", "100", "0"), row("20260106", "0059301", "9", "0")],
        "2": [row("20260105", "005930", "100", "0"), row("20260107", "005930", "50", "0")],
    }
    queries: list[dict[str, list[str]]] = []

    async def fetch(url: str) -> Fetched:
        query = parse_qs(urlsplit(url).query)
        queries.append(query)
        items = pages[query["pageNo"][0]]
        total = sum(len(page) for page in pages.values())
        body = {
            "header": {"resultCode": "00"},
            "body": {"totalCount": total, "items": {"item": items}},
        }
        return Fetched(url, json.dumps({"response": body}).encode(), "application/json")

    prices = await fetch_data_go_kr(
        fetch, "KEY", "KRX:005930", date(2026, 1, 5), date(2026, 1, 7), TODAY
    )
    assert [query["likeSrtnCd"] for query in queries] == [["005930"], ["005930"]]
    assert [(bar.session_date.day, bar.close) for bar in prices.bars] == [
        (5, Decimal(100)),
        (6, Decimal(100)),
        (7, Decimal(50)),
    ]
    assert [bar.corporate_action for bar in prices.bars] == [False, False, True]
    assert all("KEY" not in bar.source_url for bar in prices.bars)

    queries.clear()
    pages.clear()
    pages["1"] = [{**row("20260105", "", "2500", "0"), "idxNm": "코스피"}]
    index = await fetch_data_go_kr(
        fetch, "KEY", "INDEX:KOSPI", date(2026, 1, 5), date(2026, 1, 5), TODAY
    )
    assert queries[0]["idxNm"] == ["코스피"] and len(index.bars) == 1
