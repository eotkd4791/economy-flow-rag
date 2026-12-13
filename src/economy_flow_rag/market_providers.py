"""Daily price libraries: downloading is injectable, normalisation is pure."""

import importlib
import json
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, NamedTuple
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pandas

from economy_flow_rag.market_data import Bar
from economy_flow_rag.policy_transport import Fetched

Download = Callable[[str, date, date], Any]
KRX_URL = "https://data.krx.co.kr/"
DATA_GO_KR = "https://apis.data.go.kr/1160100/"
DATA_GO_KR_ENDPOINTS = {
    "stock": DATA_GO_KR + "GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2",
    "index": DATA_GO_KR + "GetMarketIndexInfoService_V2/getStockMarketIndex_V2",
}
DATA_GO_KR_PAGE = 1000
SOURCE_URLS = {"yfinance": "https://finance.yahoo.com/", "datagokr": "https://www.data.go.kr/"}
COLUMNS = {
    "datagokr": ("mkp", "hipr", "lopr", "clpr", "trqu"),
    "pykrx": ("시가", "고가", "저가", "종가", "거래량"),
    "fdr": ("Open", "High", "Low", "Close", "Volume"),
    "yfinance": ("Open", "High", "Low", "Close", "Volume"),
}
CHANGE_COLUMNS = {"pykrx": ("등락률", 100), "fdr": ("Change", 1), "datagokr": ("fltRt", 100)}
TIMEZONES = {"KRX": "Asia/Seoul", "US": "America/New_York"}
PRICE_LIMIT = 0.305
PRICE_STEP = Decimal("0.0001")
WARMUP = timedelta(days=30)


class Prices(NamedTuple):
    bars: list[Bar]
    missing: list[date]


def _download_pykrx(symbol: str, start: date, end: date) -> Any:
    stock: Any = importlib.import_module("pykrx.stock")
    window = (f"{start:%Y%m%d}", f"{end:%Y%m%d}")
    if symbol == "1001":
        return stock.get_index_ohlcv_by_date(*window, symbol, name_display=False)
    return stock.get_market_ohlcv_by_date(*window, symbol, adjusted=False)


def _download_fdr(symbol: str, start: date, end: date) -> Any:
    reader: Any = importlib.import_module("FinanceDataReader")
    return reader.DataReader(symbol, start, end)


def _download_yfinance(symbol: str, start: date, end: date) -> Any:
    yfinance: Any = importlib.import_module("yfinance")
    return yfinance.Ticker(symbol).history(
        start=start, end=end + timedelta(days=1), auto_adjust=False, actions=True
    )


def provider_symbol(provider: str, instrument_key: str) -> str:
    market, symbol = instrument_key.split(":", 1)
    if market == "INDEX":
        indexes = {("pykrx", "KOSPI"): "1001", ("fdr", "KOSPI"): "KS11"}
        indexes[("datagokr", "KOSPI")] = "코스피"
        indexes[("yfinance", "SP500")] = "^GSPC"
        return indexes[(provider, symbol)]
    if provider == "yfinance":
        return symbol.replace(".", "-")
    return f"KRX:{symbol}" if provider == "fdr" else symbol


def _number(value: Any) -> Decimal | None:
    number = None if value is None else Decimal(str(value))
    return number if number is not None and number.is_finite() else None


def _split_factors(frame: Any) -> dict[date, Decimal]:
    """How much Yahoo has divided each session's prices by splits that happened after it."""
    factors: dict[date, Decimal] = {}
    factor = Decimal(1)
    for index, row in reversed(list(frame.iterrows())):
        factors[index.date()] = factor
        ratio = _number(row.get("Stock Splits"))
        if ratio is not None and ratio > 0:
            factor *= ratio
    return factors


def normalize_prices(
    frame: Any, provider: str, instrument_key: str, today: date | None = None
) -> Prices:
    """Rows without a full positive OHLC are reported missing, never filled or interpolated."""
    market = "US" if provider == "yfinance" else "KRX"
    today = today or datetime.now(ZoneInfo(TIMEZONES[market])).date()
    opened, high, low, close, volume = COLUMNS[provider]
    bars: list[Bar] = []
    missing: list[date] = []
    previous: Decimal | None = None
    factors = _split_factors(frame) if provider == "yfinance" else {}
    for index, row in frame.iterrows():
        session: date = index.date()
        if session >= today:
            continue
        values = [_number(row[name]) for name in (opened, high, low, close)]
        if any(value is None or value <= 0 for value in values):
            missing.append(session)
            continue
        factor = factors.get(session, Decimal(1))
        o, h, lo, c = (
            (value * factor).quantize(PRICE_STEP).normalize()
            for value in values
            if value is not None
        )
        traded = _number(row.get(volume))
        is_index = instrument_key.startswith("INDEX:")
        bars.append(
            Bar(
                instrument_key=instrument_key,
                provider=provider,
                session_date=session,
                open=o,
                high=h,
                low=lo,
                close=c,
                volume=None if traded is None else (traded / factor).quantize(Decimal(1)),
                currency="USD" if market == "US" else "KRW",
                source_url=SOURCE_URLS.get(provider, KRX_URL),
                corporate_action=not is_index and _corporate_action(row, provider, previous, c),
            )
        )
        previous = c
    return Prices(bars, missing)


def _corporate_action(row: Any, provider: str, previous: Decimal | None, close: Decimal) -> bool:
    """KRX caps daily moves at 30%; a close move unlike the exchange's change rate is a reset."""
    if provider == "yfinance":
        return bool(row.get("Stock Splits", 0))
    if previous is None:
        return False
    actual = float(close / previous) - 1
    if abs(actual) > PRICE_LIMIT:
        return True
    column, scale = CHANGE_COLUMNS[provider]
    reported = _number(row.get(column))
    return reported is not None and abs(actual - float(reported) / scale) > 0.01


def fetch_prices(
    provider: str,
    instrument_key: str,
    start: date,
    end: date,
    download: Download | None = None,
    today: date | None = None,
) -> Prices:
    loader = (
        download
        or {
            "pykrx": _download_pykrx,
            "fdr": _download_fdr,
            "yfinance": _download_yfinance,
        }[provider]
    )
    through = end
    if provider == "yfinance":
        today = today or datetime.now(ZoneInfo(TIMEZONES["US"])).date()
        through = max(end, today)
    frame = loader(provider_symbol(provider, instrument_key), start - WARMUP, through)
    return _window(normalize_prices(frame, provider, instrument_key, today), start, end)


def _window(prices: Prices, start: date, end: date) -> Prices:
    return Prices(
        [bar for bar in prices.bars if start <= bar.session_date <= end],
        [session for session in prices.missing if start <= session <= end],
    )


async def fetch_data_go_kr(
    fetch: Callable[[str], Awaitable[Fetched]],
    key: str,
    instrument_key: str,
    start: date,
    end: date,
    today: date | None = None,
) -> Prices:
    """FSC daily prices from data.go.kr: unadjusted KRX stock bars or the KOSPI index."""
    symbol = provider_symbol("datagokr", instrument_key)
    is_index = instrument_key.startswith("INDEX:")
    kind, field, match = (
        ("index", "idxNm", "idxNm") if is_index else ("stock", "likeSrtnCd", "srtnCd")
    )
    rows: list[dict[str, Any]] = []
    page, total = 1, 1
    while len(rows) < total:
        query = {
            "serviceKey": key,
            "resultType": "json",
            "numOfRows": DATA_GO_KR_PAGE,
            "pageNo": page,
            "beginBasDt": f"{start - WARMUP:%Y%m%d}",
            "endBasDt": f"{end:%Y%m%d}",
            field: symbol,
        }
        body = json.loads((await fetch(f"{DATA_GO_KR_ENDPOINTS[kind]}?{urlencode(query)}")).content)
        header, result = body["response"]["header"], body["response"]["body"]
        if header["resultCode"] != "00":
            raise ValueError(f"data.go.kr returned {header['resultCode']}")
        items = (result.get("items") or {}).get("item") or []
        items = [items] if isinstance(items, dict) else items
        if not items:
            break
        rows += items
        total, page = int(result["totalCount"]), page + 1
    picked = [row for row in rows if row.get(match) == symbol]
    frame = pandas.DataFrame(picked, columns=pandas.Index(["basDt", *COLUMNS["datagokr"], "fltRt"]))
    frame.index = pandas.to_datetime(frame.pop("basDt"), format="%Y%m%d")
    frame = frame.apply(pandas.to_numeric, errors="coerce").sort_index()
    return _window(normalize_prices(frame, "datagokr", instrument_key, today), start, end)
