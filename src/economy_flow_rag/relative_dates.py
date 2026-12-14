"""Korean relative dates in a question, turned into a publication date range by code."""

import re
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import psycopg

SEOUL = ZoneInfo("Asia/Seoul")
STALE_CALENDAR_DAYS = 7
EXPRESSION = re.compile(
    r"오늘(?!날)|어제|(?:이번|지난)\s*주(?=$|[\s.,?!]|간|에|는|의|도|말|중|와|과|를|로|부터|까지|동안)"
)


def seoul_today(now: datetime | None = None) -> date:
    """The Korean calendar date of `now`, the server clock when omitted."""
    return (now or datetime.now(UTC)).astimezone(SEOUL).date()


def relative_range(
    question: str, as_of: date, previous_session: date | None
) -> tuple[date, date] | None:
    """The date range of the first of 오늘, 어제, 이번 주, 지난주 in the question, else None.

    Weeks start on Monday. 어제 runs from the previous KRX session to the day before `as_of`,
    or only that day when `previous_session` is unknown or not before it.
    """
    match = EXPRESSION.search(question)
    if not match:
        return None
    monday = as_of - timedelta(days=as_of.weekday())
    yesterday = as_of - timedelta(days=1)
    word = match.group().replace(" ", "")
    if word == "오늘":
        return as_of, as_of
    if word == "어제":
        return min(previous_session or yesterday, yesterday), yesterday
    if word == "이번주":
        return monday, as_of
    return monday - timedelta(days=7), monday - timedelta(days=1)


async def previous_session(dsn: str, as_of: date) -> date | None:
    """The latest KRX session date strictly before `as_of`.

    None when the calendar has none or its coverage ends over STALE_CALENDAR_DAYS before `as_of`.
    """
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT max(end_date) FROM market_coverage WHERE market = 'KRX'"
        )
        covered = await cursor.fetchone()
        stale_before = as_of - timedelta(days=STALE_CALENDAR_DAYS)
        if not covered or not covered[0] or covered[0] < stale_before:
            return None
        cursor = await connection.execute(
            "SELECT max(session_date) FROM market_sessions WHERE market = 'KRX' "
            "AND session_date < %s",
            (as_of,),
        )
        row = await cursor.fetchone()
    return row[0] if row else None
