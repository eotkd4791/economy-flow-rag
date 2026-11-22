from datetime import date
from typing import TypedDict

from pydantic import BaseModel


class Evidence(BaseModel):
    chunk_id: str
    report_id: str
    title: str
    company_code: str
    publisher: str
    published_at: date
    page: int
    source_url: str
    content: str
    score: float = 0.0


class HistoryMessage(TypedDict):
    role: str
    content: str
