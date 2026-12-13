"""SEC EDGAR: submissions JSON (recent and older files), then each primary HTML document."""

import json
from datetime import date
from typing import Any

from economy_flow_rag.documents import DocumentInput, Instrument
from economy_flow_rag.sources import (
    DOCUMENT_ERRORS,
    Fetch,
    build_document,
    html_sections,
    reject,
)

SUBMISSIONS = "https://data.sec.gov/submissions/"
ARCHIVES = "https://www.sec.gov/Archives/edgar/data"
FORMS = ("10-K", "10-Q", "8-K", "10-K/A", "10-Q/A", "8-K/A")


def parse_columns(columns: dict[str, list[str]], since: date, until: date) -> list[dict[str, Any]]:
    """Turn SEC's column arrays into filings of the wanted forms inside the window."""
    names: tuple[str, ...] = ("accessionNumber", "filingDate", "form", "primaryDocument")
    filings: list[dict[str, Any]] = []
    for row in zip(*(columns[name] for name in names), strict=True):
        filings.append(dict(zip(names, row, strict=True)))
    return [
        filing
        for filing in filings
        if filing["form"] in FORMS
        and filing["primaryDocument"]
        and since <= date.fromisoformat(filing["filingDate"]) <= until
    ]


def parse_filing(
    raw: bytes, filing: dict[str, str], cik: int, ticker: str, company: str
) -> DocumentInput:
    accession = filing["accessionNumber"].replace("-", "")
    return build_document(
        sections=html_sections(raw),
        raw=raw,
        source_url=f"{ARCHIVES}/{cik}/{accession}/{filing['primaryDocument']}",
        source_type="edgar",
        provider="sec",
        language="en",
        title=f"{company} {filing['form']} ({filing['filingDate']})",
        publisher=company,
        published_at=date.fromisoformat(filing["filingDate"]),
        parser_version="edgar-html-1",
        instruments=[Instrument(market="US", symbol=ticker, name=company)],
    )


async def collect_edgar(
    fetch: Fetch,
    companies: dict[str, int],
    since: date,
    until: date,
    rejected: list[str] | None = None,
) -> list[DocumentInput]:
    """`companies` maps a ticker to its CIK."""
    documents: list[DocumentInput] = []
    for ticker, cik in companies.items():
        payload = json.loads((await fetch(f"{SUBMISSIONS}CIK{cik:010d}.json")).content)
        filings = parse_columns(payload["filings"]["recent"], since, until)
        for older in payload["filings"].get("files", []):
            if older["filingTo"] >= since.isoformat() and older["filingFrom"] <= until.isoformat():
                columns = json.loads((await fetch(SUBMISSIONS + older["name"])).content)
                filings += parse_columns(columns, since, until)
        for filing in filings:
            accession = filing["accessionNumber"].replace("-", "")
            url = f"{ARCHIVES}/{cik}/{accession}/{filing['primaryDocument']}"
            raw = (await fetch(url)).content
            try:
                documents.append(parse_filing(raw, filing, cik, ticker, payload["name"]))
            except DOCUMENT_ERRORS as error:
                reject(rejected, url, error)
    return documents
