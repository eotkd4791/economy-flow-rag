"""Shared pieces of the source adapters: parsing is pure, fetching is injected."""

import re
from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from typing import Any

from bs4 import BeautifulSoup

from stock_rag.documents import DocumentInput, Section, body_of, sha256_hex
from stock_rag.policy_transport import Fetched

Fetch = Callable[[str], Awaitable[Fetched]]


class SourceError(Exception):
    """The provider answered with something that must not be stored as a document."""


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
    return date.fromisoformat(value) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) else None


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
