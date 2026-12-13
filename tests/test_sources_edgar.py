from datetime import date
from pathlib import Path

from economy_flow_rag.policy_transport import Fetched
from economy_flow_rag.sources.edgar import collect_edgar

FIXTURES = Path(__file__).parent / "fixtures/economy/edgar"


async def test_recent_and_older_filings_become_documents() -> None:
    seen: list[str] = []

    async def fetch(url: str) -> Fetched:
        seen.append(url)
        name = url.rsplit("/", 1)[1]
        path = FIXTURES / (name if name.endswith(".json") else "filing.htm")
        return Fetched(url, path.read_bytes(), "")

    quarterly, annual = await collect_edgar(
        fetch, {"AAPL": 320193}, date(2025, 10, 1), date(2026, 1, 31)
    )
    assert quarterly.source_url == (
        "https://www.sec.gov/Archives/edgar/data/320193/000032019326000010/aapl-20251227.htm"
    )
    assert (quarterly.published_at, quarterly.language) == (date(2026, 1, 30), "en")
    assert quarterly.instruments[0].key == "US:AAPL"
    assert "iPhone demand" in quarterly.body and "ignored" not in quarterly.body
    assert annual.title == "Apple Inc. 10-K (2025-10-31)"
    assert seen[0] == "https://data.sec.gov/submissions/CIK0000320193.json"
    assert not any("submissions-002" in url or "form4" in url for url in seen)
