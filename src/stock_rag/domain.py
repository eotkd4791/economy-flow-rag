from datetime import date
from typing import TypedDict

from pydantic import BaseModel


class Evidence(BaseModel):
    chunk_id: str
    report_id: str
    title: str
    company_code: str | None
    publisher: str
    published_at: date
    page: int | None
    source_url: str
    content: str
    score: float = 0.0
    locator: str | None = None
    document_version_id: str | None = None
    source_type: str | None = None
    language: str | None = None
    instruments: list[str] = []


class HistoryMessage(TypedDict):
    role: str
    content: str
