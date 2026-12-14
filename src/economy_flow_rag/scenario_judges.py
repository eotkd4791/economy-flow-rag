"""Scenario cases and the code judges that grade a workflow response against them."""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from economy_flow_rag.documents import SourceType
from economy_flow_rag.market_context import MOVES_HEADING, average_warning, model_text

DISCLAIMER = "인과관계를 뜻하지 않습니다"
MARKET_BY_PROVIDER = {
    "bok": "KR",
    "ecos": "KR",
    "dart": "KR",
    "fed": "US",
    "fred": "US",
    "sec": "US",
}


class Source(NamedTuple):
    """What the fixture knows about a cited URL; `market` is None for providers outside both."""

    source_type: str
    market: str | None


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str
    company_code: str | None = None
    published_from: date | None = None
    published_to: date | None = None
    source_types: list[SourceType] | None = None
    instrument: str | None = None


class ExpectedMove(BaseModel):
    """A hand-calculated move; percents are rounded to two decimals as the answer prints them."""

    model_config = ConfigDict(extra="forbid")
    instrument: str
    benchmark: str
    horizon: int
    base_date: date
    end_date: date
    return_pct: Decimal
    benchmark_return_pct: Decimal
    excess_pct_point: Decimal


class ExpectedAverage(BaseModel):
    """A hand-calculated average of the printed excess returns over `sample_size` issues."""

    model_config = ConfigDict(extra="forbid")
    instrument: str
    benchmark: str
    horizon: int
    sample_size: int
    average_excess_pct_point: Decimal


class ScenarioCase(BaseModel):
    """`as_of` is recorded for the date-resolution feature; the workflow has no today input yet."""

    model_config = ConfigDict(extra="forbid")
    id: str
    scenario: Literal["S1", "S2", "S3", "S4", "S5"]
    as_of: date
    known_gap: str | None = None
    turns: list[Turn] = Field(min_length=1)
    expected_status: Literal["answered", "insufficient_evidence"]
    expected_source_urls: list[str] = []
    answer_facts: list[str] = []
    min_source_types: int = 0
    markets: list[Literal["KR", "US"]] = []
    expected_moves: list[ExpectedMove] = []
    expected_averages: list[ExpectedAverage] = []
    disclaimer: bool = False


def rounded(value: object) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def move_matches(expected: ExpectedMove, actual: dict[str, Any]) -> bool:
    keys = ("instrument", "benchmark", "horizon")
    if any(actual[key] != getattr(expected, key) for key in keys):
        return False
    if (actual["base_date"], actual["end_date"]) != (
        expected.base_date.isoformat(),
        expected.end_date.isoformat(),
    ):
        return False
    return all(
        actual[key] is not None and rounded(actual[key]) == getattr(expected, key)
        for key in ("return_pct", "benchmark_return_pct", "excess_pct_point")
    )


def average_matches(expected: ExpectedAverage, actual: dict[str, Any]) -> bool:
    keys = ("instrument", "benchmark", "horizon", "sample_size")
    return all(actual[key] == getattr(expected, key) for key in keys) and (
        rounded(actual["average_excess_pct_point"]) == expected.average_excess_pct_point
    )


def judge(
    case: ScenarioCase, response: dict[str, Any], sources: dict[str, Source]
) -> dict[str, bool | None]:
    """One verdict per check; None marks a check the case does not ask for.

    `facts_ok` reads only what the model wrote. `disclaimer_ok` reads the whole answer on
    purpose: the server appends that text, so it checks the text is present, not the model.
    `averages_ok` compares the server's `move_averages` with the oracle and requires each
    average's sample warning in the answer.
    """
    cited = {citation["source_url"] for citation in response["citations"]}
    known = [sources[url] for url in cited if url in sources]
    kinds = {source.source_type for source in known}
    markets = {source.market for source in known}
    asks_mix = bool(case.min_source_types or case.markets)
    return {
        "status_matches": response["status"] == case.expected_status,
        "cited_urls_ok": set(case.expected_source_urls) <= cited
        if case.expected_source_urls
        else None,
        "facts_ok": all(fact in model_text(response["answer"]) for fact in case.answer_facts)
        if case.answer_facts
        else None,
        "source_mix_ok": len(kinds) >= case.min_source_types and set(case.markets) <= markets
        if asks_mix
        else None,
        "moves_ok": all(
            any(move_matches(move, actual) for actual in response.get("market_moves", []))
            for move in case.expected_moves
        )
        if case.expected_moves
        else None,
        "averages_ok": all(
            any(
                line.startswith(f"- 평균 {average.instrument} {average.horizon}거래일")
                and average_warning(average.sample_size) in line
                for line in response["answer"].partition(MOVES_HEADING)[2].splitlines()
            )
            and any(
                average_matches(average, actual) for actual in response.get("move_averages", [])
            )
            for average in case.expected_averages
        )
        if case.expected_averages
        else None,
        "disclaimer_ok": DISCLAIMER in response["answer"] if case.disclaimer else None,
    }


def passed(verdicts: dict[str, bool | None]) -> bool:
    return all(verdict for verdict in verdicts.values() if verdict is not None)
