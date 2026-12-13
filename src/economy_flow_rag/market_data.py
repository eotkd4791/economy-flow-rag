"""Append-only daily bars and macro observations; revisions never overwrite earlier values."""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal, Self
from uuid import uuid4

import psycopg
from psycopg.rows import DictRow, dict_row
from pydantic import BaseModel, ConfigDict, Field, model_validator

from economy_flow_rag.documents import sha256_hex

Market = Literal["KRX", "US"]
BENCHMARKS: dict[str, str] = {"KRX": "INDEX:KOSPI", "US": "INDEX:SP500"}


class Bar(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instrument_key: str
    provider: str
    session_date: date
    open: Decimal = Field(gt=0)
    high: Decimal = Field(gt=0)
    low: Decimal = Field(gt=0)
    close: Decimal = Field(gt=0)
    volume: Decimal | None = Field(default=None, ge=0)
    currency: Literal["KRW", "USD"]
    source_url: str
    corporate_action: bool = False
    id: str = ""

    @model_validator(mode="after")
    def consistent_range(self) -> Self:
        if self.high < max(self.open, self.close, self.low) or self.low > min(
            self.open, self.close
        ):
            raise ValueError("OHLC values are inconsistent")
        return self


class Series(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: Literal["ecos", "fred"]
    series_key: str = Field(min_length=1)
    title: str = Field(min_length=1)
    unit: str = Field(min_length=1)
    frequency: str = Field(min_length=1)
    source_url: str


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    period_start: date
    period_end: date
    released_at: date
    value: Decimal | None
    missing_reason: str | None = None
    vintage_key: str = Field(min_length=1)

    @model_validator(mode="after")
    def value_or_reason(self) -> Self:
        if (self.value is None) == (self.missing_reason is None):
            raise ValueError("Exactly one of value and missing_reason is required")
        if self.period_end < self.period_start or self.released_at < self.period_start:
            raise ValueError("Observation dates are inconsistent")
        return self


async def save_bars(dsn: str, bars: list[Bar]) -> int:
    """Insert unseen revisions and return how many were new."""
    created = 0
    now = datetime.now(UTC)
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        for bar in bars:
            digest = sha256_hex(bar.model_dump_json(exclude={"id", "source_url"}))
            cursor = await connection.execute(
                """INSERT INTO market_bars (id, instrument_key, provider, session_date,
                price_basis, open, high, low, close, volume, currency, source_url, collected_at,
                content_sha256, corporate_action)
                VALUES (%s,%s,%s,%s,'raw',%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (instrument_key, provider, session_date, price_basis, content_sha256)
                DO UPDATE SET collected_at=excluded.collected_at RETURNING (xmax = 0)""",
                (
                    uuid4(),
                    bar.instrument_key,
                    bar.provider,
                    bar.session_date,
                    bar.open,
                    bar.high,
                    bar.low,
                    bar.close,
                    bar.volume,
                    bar.currency,
                    bar.source_url,
                    now,
                    digest,
                    bar.corporate_action,
                ),
            )
            row = await cursor.fetchone()
            created += bool(row and row[0])
    return created


async def load_bars(
    dsn: str, instrument_key: str, provider: str, start: date, end: date
) -> dict[date, Bar]:
    """The most recently collected revision of each session."""
    async with await psycopg.AsyncConnection[DictRow].connect(
        dsn, row_factory=dict_row
    ) as connection:
        cursor = await connection.execute(
            """SELECT DISTINCT ON (session_date) id::text, instrument_key, provider,
            session_date, open, high, low, close, volume, currency, source_url, corporate_action
            FROM market_bars WHERE instrument_key=%s AND provider=%s AND price_basis='raw'
            AND session_date BETWEEN %s AND %s ORDER BY session_date, collected_at DESC""",
            (instrument_key, provider, start, end),
        )
        return {row["session_date"]: Bar.model_validate(row) for row in await cursor.fetchall()}


async def save_calendar(
    dsn: str, provider: str, market: Market, start: date, end: date, sessions: list[date]
) -> None:
    """Record benchmark trading days and the range that was fetched successfully."""
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        for session in sessions:
            await connection.execute(
                "INSERT INTO market_sessions VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (market, session),
            )
        await connection.execute(
            "INSERT INTO market_coverage(provider, market, start_date, end_date) "
            "VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            (provider, market, start, end),
        )


async def save_observations(
    dsn: str, series: Series, observations: list[Observation], now: datetime | None = None
) -> int:
    created = 0
    now = now or datetime.now(UTC)
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            """INSERT INTO macro_series (id, provider, series_key, title, unit, frequency,
            source_url) VALUES (%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (provider, series_key) DO UPDATE SET title=excluded.title,
            unit=excluded.unit, frequency=excluded.frequency RETURNING id""",
            (uuid4(), *series.model_dump().values()),
        )
        row = await cursor.fetchone()
        assert row
        for item in observations:
            inserted = await connection.execute(
                """INSERT INTO macro_observations (id, series_id, period_start, period_end,
                released_at, value, missing_reason, vintage_key, collected_at, source_url,
                content_sha256) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING""",
                (
                    uuid4(),
                    row[0],
                    item.period_start,
                    item.period_end,
                    item.released_at,
                    item.value,
                    item.missing_reason,
                    item.vintage_key,
                    now,
                    series.source_url,
                    sha256_hex(item.model_dump_json()),
                ),
            )
            created += inserted.rowcount
    return created


async def revision_day(dsn: str, series: Series) -> date | None:
    """The latest day a stored period gained a different value with no later release date."""
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            """SELECT max((o.collected_at AT TIME ZONE 'Asia/Seoul')::date)
            FROM macro_observations o JOIN macro_series s ON s.id = o.series_id
            WHERE s.provider=%s AND s.series_key=%s AND EXISTS (
                SELECT 1 FROM macro_observations p WHERE p.series_id = o.series_id
                AND p.period_start = o.period_start AND p.period_end = o.period_end
                AND p.content_sha256 <> o.content_sha256 AND p.released_at >= o.released_at
                AND p.collected_at < o.collected_at)""",
            (series.provider, series.series_key),
        )
        row = await cursor.fetchone()
    return row[0] if row else None
