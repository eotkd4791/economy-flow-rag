"""Bank of Korea ECOS StatisticSearch; release dates come from the reviewed series catalog."""

import calendar
import json
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, model_validator

from economy_flow_rag.collection_policy import PolicySkip
from economy_flow_rag.market_data import Observation, Series
from economy_flow_rag.sources import Fetch, SeriesResult, SourceError

API = "https://ecos.bok.or.kr/api/StatisticSearch"
PAGE = 1000


class EcosSeries(BaseModel):
    """`releases` maps an ECOS TIME value to the verified announcement date.

    A returned row that is not listed counts as unverified only when it is later than the last
    listed key; unlisted rows inside the range are intentional skips, such as the daily base
    rate on days without a decision.

    `"same_day"` is for a daily series whose value for day D is known on D, such as the
    won-dollar reference rate fixed that morning from the previous day's trades; every
    returned day is stored with `released_at` equal to that day.
    """

    model_config = ConfigDict(extra="forbid")
    area: Literal["interest_rate", "price", "exchange_rate", "housing"]
    stat_code: str
    item_code: str
    cycle: Literal["D", "M", "Q", "A"]
    title: str
    unit: str
    releases: dict[str, date] | Literal["same_day"]

    @model_validator(mode="after")
    def same_day_is_daily(self) -> "EcosSeries":
        if self.releases == "same_day" and self.cycle != "D":
            raise ValueError("same_day releases need a daily cycle")
        return self


def period(time: str, cycle: str) -> tuple[date, date]:
    if cycle == "D":
        day = datetime.strptime(time, "%Y%m%d").date()
        return day, day
    year = int(time[:4])
    if cycle == "A":
        return date(year, 1, 1), date(year, 12, 31)
    first = int(time[-1]) * 3 - 2 if cycle == "Q" else int(time[4:6])
    last = first + 2 if cycle == "Q" else first
    return date(year, first, 1), date(year, last, calendar.monthrange(year, last)[1])


def time_code(day: date, cycle: str) -> str:
    if cycle == "Q":
        return f"{day.year}Q{(day.month - 1) // 3 + 1}"
    return day.strftime({"D": "%Y%m%d", "M": "%Y%m", "A": "%Y"}[cycle])


def parse_rows(raw: bytes) -> tuple[list[dict[str, Any]], int]:
    payload: dict[str, Any] = json.loads(raw)
    if "StatisticSearch" in payload:
        body = payload["StatisticSearch"]
        return body["row"], int(body["list_total_count"])
    code = payload.get("RESULT", {}).get("CODE", "unknown")
    if code == "INFO-200":
        return [], 0
    if code == "ERROR-602":
        raise PolicySkip("quota_exceeded")
    raise SourceError(f"ECOS returned {code}")


def parse_observations(rows: list[dict[str, Any]], config: EcosSeries) -> SeriesResult:
    observations: list[Observation] = []
    skipped = 0
    for row in rows:
        start, end = period(row["TIME"], config.cycle)
        released = start if config.releases == "same_day" else config.releases.get(row["TIME"])
        if released is None:
            skipped += row["TIME"] > max(config.releases, default="")
            continue
        try:
            value = Decimal((row.get("DATA_VALUE") or "").replace(",", ""))
        except InvalidOperation:
            value = None
        observations.append(
            Observation(
                period_start=start,
                period_end=end,
                released_at=released,
                value=value,
                missing_reason=None if value is not None else "not_provided",
                vintage_key=released.isoformat(),
            )
        )
    series = Series(
        provider="ecos",
        series_key=f"{config.stat_code}/{config.item_code}/{config.cycle}",
        title=config.title,
        unit=config.unit,
        frequency=config.cycle,
        source_url=(
            f"https://ecos.bok.or.kr/?statCode={quote(config.stat_code)}"
            f"&itemCode={quote(config.item_code)}&cycle={config.cycle}"
        ),
    )
    return SeriesResult(series, observations, skipped)


async def collect_ecos(
    fetch: Fetch, key: str, catalog: list[EcosSeries], since: date, until: date
) -> list[SeriesResult]:
    results: list[SeriesResult] = []
    for config in catalog:
        rows: list[dict[str, Any]] = []
        start, total = 1, 1
        while start <= total:
            url = "/".join(
                [
                    API,
                    quote(key, safe=""),
                    "json/kr",
                    str(start),
                    str(start + PAGE - 1),
                    config.stat_code,
                    config.cycle,
                    time_code(since, config.cycle),
                    time_code(until, config.cycle),
                    config.item_code,
                ]
            )
            page, total = parse_rows((await fetch(url)).content)
            rows += page
            start += PAGE
        results.append(parse_observations(rows, config))
    return results
