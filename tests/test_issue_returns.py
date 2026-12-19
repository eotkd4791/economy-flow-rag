import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest

from economy_flow_rag import market_context
from economy_flow_rag.database import migrate
from economy_flow_rag.issue_returns import compute_moves, contiguous_sessions, load_moves
from economy_flow_rag.issues import Issue
from economy_flow_rag.market_data import Bar, save_bars, save_calendar
from economy_flow_rag.models import MessageInput
from economy_flow_rag.settings import Settings

ORACLE = json.loads((Path(__file__).parent / "fixtures/economy/returns/oracle.json").read_text())


def bar(key: str, session: date, close: str, split: bool = False) -> Bar:
    price = Decimal(close)
    return Bar(
        instrument_key=key,
        provider="p",
        session_date=session,
        open=price,
        high=price,
        low=price,
        close=price,
        currency="KRW",
        source_url="https://data.krx.co.kr/",
        corporate_action=split,
        id=f"{key}-{session}",
    )


def scenario(instrument: str) -> tuple[date, list[date], dict[date, Bar], dict[date, Bar]]:
    market = ORACLE["markets"][instrument]
    base = date.fromisoformat(market["base"])
    issue = date.fromisoformat(market["issue_date"])
    sessions = [base]
    day = issue
    while len(sessions) < 21:
        if day.weekday() < 5 and day.isoformat() not in market["holidays"]:
            sessions.append(day)
        day += timedelta(days=1)
    prices = {
        session: bar(instrument, session, ORACLE["stock"].get(str(number), "100"))
        for number, session in enumerate(sessions)
    }
    index = {
        session: bar("INDEX", session, ORACLE["index"].get(str(number), "1000"))
        for number, session in enumerate(sessions)
    }
    return issue, sessions, prices, index


@pytest.mark.parametrize("instrument", ["KRX:005930", "US:AAPL"])
def test_hand_calculated_returns(instrument: str) -> None:
    issue, sessions, prices, index = scenario(instrument)
    moves = compute_moves(issue, instrument, "p", sessions, prices, index)
    for move in moves:
        stock, benchmark, excess = ORACLE["expected"][str(move.horizon)]
        assert move.return_pct == Decimal(stock)
        assert move.benchmark_return_pct == Decimal(benchmark)
        assert move.excess_pct_point == Decimal(excess)
        assert move.base_date == date.fromisoformat(ORACLE["markets"][instrument]["base"])
        assert len(move.bar_ids) == 4
    assert moves[0].end_date == sessions[1]
    assert moves[0].benchmark == ("INDEX:KOSPI" if instrument[0] == "K" else "INDEX:SP500")


def test_gaps_splits_and_immature_horizons_are_unavailable() -> None:
    issue, sessions, prices, index = scenario("US:AAPL")
    del prices[sessions[3]]
    reasons = [
        move.unavailable_reason
        for move in compute_moves(issue, "US:AAPL", "p", sessions, prices, index)
    ]
    assert reasons == [None, "missing_price", "missing_price"]
    issue, sessions, prices, index = scenario("US:AAPL")
    prices[sessions[2]] = bar("US:AAPL", sessions[2], "25", split=True)
    del index[sessions[20]]
    moves = compute_moves(issue, "US:AAPL", "p", sessions, prices, index)
    assert [move.unavailable_reason for move in moves] == [
        None,
        "corporate_action",
        "missing_benchmark",
    ]
    short = compute_moves(issue, "US:AAPL", "p", sessions[:3], prices, index)
    assert short[1].unavailable_reason == "not_yet_available" and short[1].return_pct is None
    early = compute_moves(sessions[0], "US:AAPL", "p", sessions, prices, index)
    assert early[0].unavailable_reason == "no_base_session"


def test_collection_gap_does_not_compress_the_horizon() -> None:
    sessions = [date(2026, 1, 5), date(2026, 1, 6), date(2026, 3, 2)]
    ranges = [(date(2026, 1, 1), date(2026, 1, 31)), (date(2026, 3, 1), date(2026, 3, 31))]
    assert contiguous_sessions(sessions, ranges, date(2026, 1, 6)) == sessions[:2]
    assert contiguous_sessions(sessions, [], date(2026, 1, 6)) == []


async def test_moves_are_computed_from_stored_bars(empty_schema: str) -> None:
    await migrate(empty_schema)
    issue, sessions, prices, index = scenario("KRX:005930")
    stored = list(prices.values()) + [
        item.model_copy(update={"instrument_key": "INDEX:KOSPI"}) for item in index.values()
    ]
    await save_bars(empty_schema, [item.model_copy(update={"id": ""}) for item in stored])
    await save_calendar(empty_schema, "p", "KRX", sessions[0], sessions[-1], sessions)
    moves = await load_moves(empty_schema, issue, "KRX:005930", "p", sessions[-1])
    assert [move.excess_pct_point for move in moves] == [Decimal(8), Decimal(-15), Decimal(10)]


async def test_issue_after_collected_prices_is_not_yet_available(empty_schema: str) -> None:
    await migrate(empty_schema)
    await save_calendar(
        empty_schema, "p", "KRX", date(2026, 1, 1), date(2026, 1, 9), [date(2026, 1, 9)]
    )
    for issue in (date(2026, 1, 10), date(2026, 1, 12), date(2026, 3, 2)):
        moves = await load_moves(empty_schema, issue, "KRX:005930", "p", date(2026, 12, 31))
        assert {move.unavailable_reason for move in moves} == {"not_yet_available"}, issue


async def test_moves_use_only_prices_through_the_given_day(empty_schema: str) -> None:
    await migrate(empty_schema)
    issue, sessions, prices, index = scenario("KRX:005930")
    stored = list(prices.values()) + [
        item.model_copy(update={"instrument_key": "INDEX:KOSPI"}) for item in index.values()
    ]
    await save_bars(empty_schema, [item.model_copy(update={"id": ""}) for item in stored])
    await save_calendar(empty_schema, "p", "KRX", sessions[0], sessions[-1], sessions)
    moves = await load_moves(empty_schema, issue, "KRX:005930", "p", sessions[5])
    assert [move.excess_pct_point for move in moves[:2]] == [Decimal(8), Decimal(-15)]
    assert moves[2].unavailable_reason == "not_yet_available"
    assert all(move.end_date is None or move.end_date <= sessions[5] for move in moves)
    early = await load_moves(empty_schema, issue, "KRX:005930", "p", sessions[0])
    assert {move.unavailable_reason for move in early} == {"not_yet_available"}
    long_before = await load_moves(
        empty_schema, issue, "KRX:005930", "p", issue - timedelta(days=31)
    )
    assert {move.unavailable_reason for move in long_before} == {"not_yet_available"}


async def test_market_context_stops_at_the_day_before_the_question(
    empty_schema: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await migrate(empty_schema)
    _, sessions, prices, index = scenario("KRX:005930")
    stored = list(prices.values()) + [
        item.model_copy(update={"instrument_key": "INDEX:KOSPI"}) for item in index.values()
    ]
    await save_bars(
        empty_schema,
        [item.model_copy(update={"id": "", "provider": "pykrx"}) for item in stored],
    )
    await save_calendar(empty_schema, "pykrx", "KRX", sessions[0], sessions[-1], sessions)
    issue = sessions[1]

    async def one_issue(*args: object, **kwargs: object) -> list[Issue]:
        return [Issue("i", "이슈", issue, ["KRX:005930"])]

    monkeypatch.setattr(market_context, "find_issues", one_issue)
    context = market_context.stored_market_context(
        Settings(database_url=empty_schema, market_provider_krx="pykrx")
    )
    message = MessageInput(request_id=uuid4(), question="q", issue_id=uuid4())
    same_day = await context(message, [], issue)
    assert {move.unavailable_reason for move in same_day} == {"not_yet_available"}
    next_day = await context(message, [], sessions[2])
    assert next_day[0].end_date == issue and next_day[0].unavailable_reason is None
