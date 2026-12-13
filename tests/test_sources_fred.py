from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlsplit

from economy_flow_rag.policy_transport import Fetched
from economy_flow_rag.sources import macro_document
from economy_flow_rag.sources.fred import collect_fred, period_end

FIXTURES = Path(__file__).parent / "fixtures/economy/fred"
FILES = {
    "/fred/series": "series.json",
    "/fred/series/release": "release.json",
    "/fred/release/dates": "release_dates.json",
    "/fred/series/observations": "observations.json",
}


async def test_vintages_units_and_verified_release_dates() -> None:
    async def fetch(url: str) -> Fetched:
        return Fetched(url, (FIXTURES / FILES[urlsplit(url).path]).read_bytes(), "")

    (result,) = await collect_fred(fetch, "KEY", ["CPIAUCSL"], date(2025, 12, 1), date(2026, 3, 1))
    assert (result.series.unit, result.series.frequency) == ("Index 1982-1984=100", "M")
    assert result.skipped == 1
    first, revised, missing = result.observations
    assert (first.period_start, first.released_at) == (date(2025, 12, 1), date(2026, 1, 14))
    assert (revised.value, revised.vintage_key) == (Decimal("324.2"), "2026-02-11")
    assert missing.value is None and missing.missing_reason
    document = macro_document(result, "FRED", "en")
    assert document and "324.2" in document.body and "324.0" not in document.body
    assert document.source_url == "https://fred.stlouisfed.org/series/CPIAUCSL"


def test_period_ends() -> None:
    assert period_end(date(2026, 1, 1), "M") == date(2026, 1, 31)
    assert period_end(date(2025, 10, 1), "Q") == date(2025, 12, 31)
    assert period_end(date(2026, 1, 5), "D") == date(2026, 1, 5)
