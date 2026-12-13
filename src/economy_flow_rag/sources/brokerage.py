"""Public research PDFs from registered brokers; Hana keeps using data/reports.json."""

import io
import json
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field

from economy_flow_rag.documents import DocumentInput, Instrument, Section
from economy_flow_rag.ingestion import extract_pages
from economy_flow_rag.sources import (
    DOCUMENT_ERRORS,
    Fetch,
    SourceError,
    build_document,
    detect_language,
    reject,
)


class BrokerReport(BaseModel):
    model_config = ConfigDict(extra="ignore")
    title: str = Field(min_length=1)
    company_code: str = Field(pattern=r"^[0-9]{6}$")
    publisher: str = Field(min_length=1)
    published_at: date
    source_url: str
    first_page_body_left_ratio: float = Field(default=0, ge=0, le=0.5)


def load_manifest(path: Path) -> list[BrokerReport]:
    return [BrokerReport.model_validate(item) for item in json.loads(path.read_text())]


def parse_brokerage(raw: bytes, report: BrokerReport, provider: str) -> DocumentInput:
    if not raw.startswith(b"%PDF-"):
        raise SourceError("Downloaded document is not a PDF")
    try:
        pages = extract_pages(io.BytesIO(raw), report.first_page_body_left_ratio)
    except ValueError as error:
        raise SourceError(str(error)) from None
    sections = [
        Section(locator=f"page {number}", text=text, page=number)
        for number, text in pages
        if text.strip()
    ]
    return build_document(
        sections=sections,
        raw=raw,
        source_url=report.source_url,
        source_type="brokerage_pdf",
        provider=provider,
        language=detect_language(" ".join(item.text for item in sections)),
        title=report.title,
        publisher=report.publisher,
        published_at=report.published_at,
        parser_version="brokerage-pdf-1",
        instruments=[Instrument(market="KRX", symbol=report.company_code)],
    )


async def collect_brokerage(
    fetch: Fetch,
    provider: str,
    reports: list[BrokerReport],
    rejected: list[str] | None = None,
) -> list[DocumentInput]:
    documents: list[DocumentInput] = []
    for report in reports:
        try:
            if not urlsplit(report.source_url).path.lower().endswith(".pdf"):
                raise SourceError("Brokerage source URL must be a PDF")
            raw = (await fetch(report.source_url)).content
            documents.append(parse_brokerage(raw, report, provider))
        except DOCUMENT_ERRORS as error:
            reject(rejected, report.source_url, error)
    return documents
