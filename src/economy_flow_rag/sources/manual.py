"""A single user-supplied HTML link; outgoing links are never followed."""

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from economy_flow_rag.documents import DocumentInput, Instrument
from economy_flow_rag.policy_transport import PolicyTransport
from economy_flow_rag.sources import (
    SourceError,
    build_document,
    detect_language,
    html_published,
    html_sections,
    html_title,
)


class ManualMetadata(BaseModel):
    """`terms_reviewed` records that the user checked the site's terms for this link."""

    model_config = ConfigDict(extra="forbid")
    terms_reviewed: Literal[True]
    publisher: str = Field(min_length=1)
    instruments: list[Instrument]
    title: str | None = None
    published_at: date | None = None
    language: Literal["ko", "en"] | None = None


def parse_manual(raw: bytes, url: str, metadata: ManualMetadata) -> DocumentInput:
    sections = html_sections(raw)
    published = metadata.published_at or html_published(raw)
    if published is None:
        raise SourceError("Page has no publication date; add published_at to the metadata")
    return build_document(
        sections=sections,
        raw=raw,
        source_url=url,
        source_type="manual_html",
        provider="manual",
        language=metadata.language or detect_language(" ".join(item.text for item in sections)),
        title=metadata.title or html_title(raw),
        publisher=metadata.publisher,
        published_at=published,
        parser_version="html-1",
        instruments=metadata.instruments,
    )


async def collect_link(
    transport: PolicyTransport, url: str, metadata: ManualMetadata
) -> DocumentInput:
    fetched = await transport.fetch(url, None)
    if "html" not in fetched.content_type:
        raise SourceError("Manual links must point at an HTML page")
    return parse_manual(fetched.content, url, metadata)
