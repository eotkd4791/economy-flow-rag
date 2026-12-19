"""Price returns 1, 5 and 20 sessions after an issue, compared with the market index."""

from datetime import date, timedelta
from decimal import Decimal

import psycopg
from pydantic import BaseModel

from economy_flow_rag.market_data import BENCHMARKS, Bar, load_bars

HORIZONS = (1, 5, 20)
CALCULATION_VERSION = "price-return-1"


class MarketMove(BaseModel):
    """Percent values are null exactly when `unavailable_reason` is set."""

    instrument: str
    benchmark: str
    horizon: int
    base_date: date | None = None
    end_date: date | None = None
    return_pct: Decimal | None = None
    benchmark_return_pct: Decimal | None = None
    excess_pct_point: Decimal | None = None
    unavailable_reason: str | None = None
    provider: str
    source_url: str | None = None
    bar_ids: list[str] = []
    calculation_version: str = CALCULATION_VERSION
    issue_id: str | None = None
    issue_title: str | None = None
    issue_date: date | None = None


class MoveAverage(BaseModel):
    """Mean excess return over the issues behind one instrument and horizon."""

    instrument: str
    benchmark: str
    horizon: int
    sample_size: int
    average_excess_pct_point: Decimal


def compute_moves(
    issue_date: date,
    instrument: str,
    provider: str,
    sessions: list[date],
    prices: dict[date, Bar],
    index: dict[date, Bar],
) -> list[MarketMove]:
    """C0 is the close before the issue date; the issue date, if open, is session one."""
    benchmark = BENCHMARKS[instrument.split(":")[0]]
    ordered = sorted(sessions)
    before = [session for session in ordered if session < issue_date]
    after = [session for session in ordered if session >= issue_date]
    moves: list[MarketMove] = []
    for horizon in HORIZONS:
        move = MarketMove(
            instrument=instrument, benchmark=benchmark, horizon=horizon, provider=provider
        )
        moves.append(move)
        if not before:
            move.unavailable_reason = "no_base_session"
            continue
        if len(after) < horizon:
            move.unavailable_reason = "not_yet_available"
            continue
        base, end = before[-1], after[horizon - 1]
        move.base_date, move.end_date = base, end
        window = [base, *after[:horizon]]
        if any(session not in prices for session in window):
            move.unavailable_reason = "missing_price"
        elif base not in index or end not in index:
            move.unavailable_reason = "missing_benchmark"
        elif any(prices[session].corporate_action for session in window[1:]):
            move.unavailable_reason = "corporate_action"
        else:
            move.return_pct = (prices[end].close / prices[base].close - 1) * 100
            move.benchmark_return_pct = (index[end].close / index[base].close - 1) * 100
            move.excess_pct_point = move.return_pct - move.benchmark_return_pct
            move.source_url = prices[end].source_url
            move.bar_ids = [
                prices[base].id,
                prices[end].id,
                index[base].id,
                index[end].id,
            ]
    return moves


async def load_moves(
    dsn: str, issue_date: date, instrument: str, provider: str, through: date
) -> list[MarketMove]:
    """Compute from stored bars, using only sessions inside a successfully collected range.

    No session after `through` is read, so a horizon that ends later is not yet available.
    """
    market = instrument.split(":")[0]
    start = issue_date - timedelta(days=30)
    end = min(issue_date + timedelta(days=60), through)
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT start_date, end_date FROM market_coverage "
            "WHERE provider=%s AND market=%s ORDER BY start_date",
            (provider, market),
        )
        ranges = await cursor.fetchall()
        if issue_date > through or (ranges and issue_date > max(last for _, last in ranges)):
            return [
                MarketMove(
                    instrument=instrument,
                    benchmark=BENCHMARKS[market],
                    horizon=horizon,
                    provider=provider,
                    unavailable_reason="not_yet_available",
                )
                for horizon in HORIZONS
            ]
        cursor = await connection.execute(
            "SELECT session_date FROM market_sessions WHERE market=%s "
            "AND session_date BETWEEN %s AND %s ORDER BY 1",
            (market, start, end),
        )
        sessions = [row[0] for row in await cursor.fetchall()]
    return compute_moves(
        issue_date,
        instrument,
        provider,
        contiguous_sessions(sessions, ranges, issue_date),
        await load_bars(dsn, instrument, provider, start, end),
        await load_bars(dsn, BENCHMARKS[market], provider, start, end),
    )


def contiguous_sessions(
    sessions: list[date], ranges: list[tuple[date, date]], issue_date: date
) -> list[date]:
    """Drop sessions beyond a collection gap so that a gap never shortens a horizon."""
    merged: list[tuple[date, date]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + timedelta(days=1):
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    for start, end in merged:
        if start < issue_date <= end + timedelta(days=1):
            return [session for session in sessions if start <= session <= end]
    return []
