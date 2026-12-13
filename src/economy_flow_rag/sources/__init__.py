"""Shared pieces of the source adapters: parsing is pure, fetching is injected."""

import logging
import re
import zipfile
import zlib
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any, NamedTuple

from bs4 import BeautifulSoup
from pdfminer.psexceptions import PSException
from pdfplumber.utils.exceptions import PdfminerException

from economy_flow_rag.documents import DocumentInput, Section, body_of, sha256_hex
from economy_flow_rag.market_data import Observation, Series
from economy_flow_rag.policy_transport import Fetched

logger = logging.getLogger(__name__)
Fetch = Callable[[str], Awaitable[Fetched]]


class SourceError(Exception):
    """The provider answered with something that must not be stored as a document."""


DOCUMENT_ERRORS = (
    SourceError,
    ValueError,
    KeyError,
    PdfminerException,
    PSException,
    zipfile.BadZipFile,
    zlib.error,
)


def reject(rejected: list[str] | None, url: str, error: Exception) -> None:
    """Record one bad document and continue, or raise when the caller collects nothing."""
    if rejected is None:
        raise error
    logger.warning("rejected document url=%s error=%s", url, type(error).__name__)
    rejected.append(url)


def build_document(*, sections: list[Section], raw: bytes, **fields: Any) -> DocumentInput:
    if not sections:
        raise SourceError("Document has no readable text")
    return DocumentInput(
        sections=sections,
        raw_sha256=sha256_hex(raw),
        content_sha256=sha256_hex(body_of(sections)),
        collected_at=datetime.now(UTC),
        **fields,
    )


def detect_language(text: str) -> str:
    hangul = len(re.findall(r"[가-힣]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return "ko" if hangul * 2 > latin else "en"


def html_title(raw: bytes) -> str:
    soup = BeautifulSoup(raw, "html.parser")
    tag = soup.find("h1") or soup.find("title")
    return tag.get_text(" ", strip=True) if tag else ""


def html_published(raw: bytes) -> date | None:
    soup = BeautifulSoup(raw, "html.parser")
    meta = soup.find("meta", attrs={"property": "article:published_time"})
    value = str(meta.get("content", ""))[:10] if meta else ""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def html_sections(raw: bytes) -> list[Section]:
    """Main-content text split at headings; navigation, scripts and forms are dropped."""
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "header", "footer", "aside", "form"]):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup.body or soup
    headings = {tag.get_text(" ", strip=True) for tag in root.find_all(["h1", "h2", "h3"])}
    groups: list[tuple[str, list[str]]] = [("", [])]
    for line in root.get_text("\n", strip=True).split("\n"):
        if line in headings:
            groups.append((line, [line]))
        else:
            groups[-1][1].append(line)
    filled = [(heading, "\n".join(lines).strip()) for heading, lines in groups]
    return [
        Section(locator=f"section {number}" + (f": {heading[:80]}" if heading else ""), text=text)
        for number, (heading, text) in enumerate(
            [item for item in filled if item[1] and item[1] != item[0]], 1
        )
    ]


class SeriesResult(NamedTuple):
    series: Series
    observations: list[Observation]
    skipped: int


def macro_document(
    result: SeriesResult, publisher: str, language: str, revised_on: date | None = None
) -> DocumentInput | None:
    """The latest value of each recent period as a searchable, citable text.

    A value revised without a new release date was unknowable before the day it was
    collected, so `revised_on` keeps the version from being dated earlier than that.
    """
    latest: dict[date, Observation] = {}
    for item in sorted(result.observations, key=lambda item: item.released_at):
        latest[item.period_start] = item
    if not latest:
        return None
    series = result.series
    lines = [f"{series.title} (unit: {series.unit}, frequency: {series.frequency})"]
    lines += [
        f"{item.period_start} ~ {item.period_end}: "
        f"{item.value if item.value is not None else item.missing_reason} "
        f"(released {item.released_at})"
        for _, item in sorted(latest.items())[-24:]
    ]
    text = "\n".join(lines)
    return build_document(
        sections=[Section(locator="observations", text=text)],
        raw=text.encode(),
        source_url=series.source_url,
        source_type=series.provider,
        provider=series.provider,
        language=language,
        title=series.title,
        publisher=publisher,
        published_at=max(
            [item.released_at for item in latest.values()] + ([revised_on] if revised_on else [])
        ),
        parser_version="macro-1",
        instruments=[],
    )
