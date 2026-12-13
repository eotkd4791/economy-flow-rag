"""BOK and Fed publications: a listing page links to HTML statements or PDF reports."""

import io
import re
from datetime import date
from typing import Literal
from urllib.parse import urljoin, urlsplit

import pdfplumber
from bs4 import BeautifulSoup
from pydantic import BaseModel, ConfigDict

from economy_flow_rag.collection_policy import PolicySkip
from economy_flow_rag.documents import DocumentInput, Section
from economy_flow_rag.sources import (
    DOCUMENT_ERRORS,
    Fetch,
    SourceError,
    build_document,
    html_published,
    html_sections,
    html_title,
    reject,
)

MAX_PAGES = 200


class Bank(BaseModel):
    """`link_pattern` selects publication links on the listing page."""

    model_config = ConfigDict(extra="forbid")
    provider: Literal["bok", "fed"]
    publisher: str
    language: Literal["ko", "en"]
    listing_url: str
    link_pattern: str


def date_in_url(url: str) -> date | None:
    """A YYYYMMDD in the path that is not part of a longer number; query IDs are ignored.

    FOMC minutes are named after the meeting, weeks before they are released.
    """
    if "fomcminutes" in urlsplit(url).path.lower():
        return None
    pattern = r"(?<!\d)(20\d{2})[-_]?(\d{2})[-_]?(\d{2})(?!\d)"
    for year, month, day in re.findall(pattern, urlsplit(url).path):
        try:
            return date(int(year), int(month), int(day))
        except ValueError:
            continue
    return None


def discover(raw: bytes, bank: Bank) -> list[tuple[str, str]]:
    soup = BeautifulSoup(raw, "html.parser")
    links: dict[str, str] = {}
    for anchor in soup.find_all("a", href=True):
        url = urljoin(bank.listing_url, str(anchor["href"]))
        if re.search(bank.link_pattern, url):
            links.setdefault(url, anchor.get_text(" ", strip=True))
    return list(links.items())


def pdf_sections(raw: bytes) -> list[Section]:
    if not raw.startswith(b"%PDF-"):
        raise SourceError("Document is not a PDF")
    with pdfplumber.open(io.BytesIO(raw)) as pdf:
        if len(pdf.pages) > MAX_PAGES:
            raise SourceError("PDF has too many pages")
        texts = [(number, page.extract_text() or "") for number, page in enumerate(pdf.pages, 1)]
    if sum(len(text) for _, text in texts) < 100:
        raise SourceError("PDF has no usable text; OCR is outside this project's scope")
    return [
        Section(locator=f"page {number}", text=text, page=number)
        for number, text in texts
        if text.strip()
    ]


def parse_publication(
    raw: bytes, url: str, link_text: str, bank: Bank, published: date
) -> DocumentInput:
    is_pdf = raw.startswith(b"%PDF-")
    return build_document(
        sections=pdf_sections(raw) if is_pdf else html_sections(raw),
        raw=raw,
        source_url=url,
        source_type="central_bank",
        provider=bank.provider,
        language=bank.language,
        title=(link_text if is_pdf else html_title(raw)) or link_text,
        publisher=bank.publisher,
        published_at=published,
        parser_version="central-bank-1",
        instruments=[],
    )


async def collect_central_bank(
    fetch: Fetch, bank: Bank, since: date, until: date, rejected: list[str] | None = None
) -> tuple[list[DocumentInput], int]:
    """Return documents in the window and how many links were skipped (denied or undated)."""
    documents: list[DocumentInput] = []
    undated = 0
    for url, link_text in discover((await fetch(bank.listing_url)).content, bank):
        published = date_in_url(url)
        if published and not since <= published <= until:
            continue
        try:
            raw = (await fetch(url)).content
        except PolicySkip:
            undated += 1
            continue
        published = published or (None if raw.startswith(b"%PDF-") else html_published(raw))
        if published is None:
            undated += 1
        elif since <= published <= until:
            try:
                documents.append(parse_publication(raw, url, link_text, bank, published))
            except DOCUMENT_ERRORS as error:
                reject(rejected, url, error)
    return documents, undated
