import json
import re
from datetime import date
from pathlib import Path

import pytest
from pdf import make_pdf

from economy_flow_rag.policy_transport import Fetched
from economy_flow_rag.sources import SourceError
from economy_flow_rag.sources.central_bank import (
    Bank,
    collect_central_bank,
    date_in_url,
    pdf_sections,
)

FIXTURES = Path(__file__).parent / "fixtures/economy/central_bank"
PDF = make_pdf(
    "Monetary policy report: inflation is expected to ease gradually this year.",
    "The policy rate remains restrictive while growth stays moderate overall.",
    pages=2,
)
FED = Bank(
    provider="fed",
    publisher="Federal Reserve",
    language="en",
    listing_url="https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
    link_pattern=r"monetary\d{8}a\d?\.(htm|pdf)$",
)
BOK = Bank(
    provider="bok",
    publisher="한국은행",
    language="ko",
    listing_url="https://www.bok.or.kr/portal/list.do",
    link_pattern=r"/portal/(bbs/view|file/)",
)


def fetcher(listing: str, statement: str):
    async def fetch(url: str) -> Fetched:
        if url.endswith(("fomccalendars.htm", "list.do")):
            body = (FIXTURES / listing).read_bytes()
        elif url.endswith(".pdf"):
            body = PDF
        elif url.endswith("nttId=2"):
            body = b"<html><body><p>no date</p></body></html>"
        else:
            body = (FIXTURES / statement).read_bytes()
        return Fetched(url, body, "")

    return fetch


async def test_fed_html_and_pdf() -> None:
    documents, undated = await collect_central_bank(
        fetcher("fed_listing.html", "fed_statement.html"),
        FED,
        date(2026, 1, 1),
        date(2026, 1, 31),
    )
    statement, note = documents
    assert undated == 0
    assert statement.title == "Federal Reserve issues FOMC statement"
    assert (statement.published_at, statement.language) == (date(2026, 1, 28), "en")
    assert note.title == "Implementation note"
    assert [item.page for item in note.sections] == [1, 2]


async def test_bok_html_and_pdf_skip_undated_links() -> None:
    documents, undated = await collect_central_bank(
        fetcher("bok_listing.html", "bok_statement.html"),
        BOK,
        date(2026, 1, 1),
        date(2026, 3, 1),
    )
    assert undated == 1
    assert [(item.provider, item.published_at) for item in documents] == [
        ("bok", date(2026, 1, 15)),
        ("bok", date(2026, 2, 26)),
    ]
    assert "기준금리를 유지" in documents[0].body
    assert documents[1].sections[0].locator == "page 1"


def test_scanned_or_non_pdf_content_is_rejected() -> None:
    for payload in (make_pdf("x"), b"<html></html>"):
        with pytest.raises(SourceError):
            pdf_sections(payload)


def test_identifiers_are_not_read_as_publication_dates() -> None:
    assert date_in_url("https://www.bok.or.kr/view.do?nttId=20260101") is None
    assert date_in_url("https://www.bok.or.kr/file/1202601015.pdf") is None
    assert date_in_url("https://example.org/monetary20260128a1.pdf") == date(2026, 1, 28)


async def test_minutes_meeting_date_is_not_a_publication_date() -> None:
    listing = b'<a href="/monetarypolicy/fomcminutes20260128.htm">Minutes</a>'

    async def fetch(url: str) -> Fetched:
        if url == FED.listing_url:
            return Fetched(url, listing, "")
        return Fetched(url, (FIXTURES / "fed_statement.html").read_bytes(), "")

    bank = FED.model_copy(update={"link_pattern": r"fomcminutes\d{8}"})
    documents, skipped = await collect_central_bank(
        fetch, bank, date(2026, 1, 1), date(2026, 3, 31)
    )
    assert documents == [] and skipped == 1
    shipped = json.loads((Path(__file__).parents[1] / "data/sources.json").read_text())
    pattern = shipped["central_banks"][0]["bank"]["link_pattern"]
    assert not re.search(pattern, "https://f.gov/monetarypolicy/files/fomcminutes20260128.pdf")
    assert re.search(pattern, "https://f.gov/newsevents/pressreleases/monetary20260128a.htm")


async def test_one_unreadable_publication_does_not_stop_the_others() -> None:
    listing = (
        b'<a href="/monetary20260102a.pdf"></a><a href="/monetary20260103a.pdf">Corrupt</a>'
        b'<a href="/monetary20260104a.htm">Statement</a>'
    )

    async def fetch(url: str) -> Fetched:
        if url == FED.listing_url:
            return Fetched(url, listing, "")
        if url.endswith("02a.pdf"):
            return Fetched(url, PDF, "")
        if url.endswith("03a.pdf"):
            return Fetched(url, b"%PDF-1.7 truncated", "")
        return Fetched(url, (FIXTURES / "fed_statement.html").read_bytes(), "")

    rejected: list[str] = []
    documents, _ = await collect_central_bank(
        fetch, FED, date(2026, 1, 1), date(2026, 1, 31), rejected
    )
    assert [item.published_at.day for item in documents] == [4]
    assert len(rejected) == 2


async def test_an_impossible_meta_date_only_skips_that_page() -> None:
    listing = (
        b'<a href="/portal/bbs/view.do?nttId=1">bad</a><a href="/portal/bbs/view.do?nttId=2">ok</a>'
    )
    good = (FIXTURES / "bok_statement.html").read_bytes()

    async def fetch(url: str) -> Fetched:
        if url == BOK.listing_url:
            return Fetched(url, listing, "")
        bad = good.replace(b"2026-01-15", b"2026-02-30")
        return Fetched(url, bad if url.endswith("nttId=1") else good, "")

    documents, skipped = await collect_central_bank(
        fetch, BOK, date(2026, 1, 1), date(2026, 3, 31), []
    )
    assert [item.published_at for item in documents] == [date(2026, 1, 15)]
    assert skipped == 1
