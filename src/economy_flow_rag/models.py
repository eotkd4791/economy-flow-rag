from datetime import date
from typing import Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from economy_flow_rag.documents import SourceType
from economy_flow_rag.issue_returns import MarketMove, MoveAverage


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    length: Literal["short", "normal", "detailed"] = "normal"
    level: Literal["beginner", "standard"] = "standard"


class MessageInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    request_id: UUID
    question: str = Field(min_length=1, max_length=2000)
    company_code: str | None = Field(default=None, pattern=r"^\d{6}$")
    published_from: date | None = None
    published_to: date | None = None
    source_types: list[SourceType] | None = Field(default=None, min_length=1, max_length=6)
    instrument: str | None = Field(default=None, pattern=r"^(KRX:\d{6}|US:[A-Z0-9.-]{1,10})$")
    issue_id: UUID | None = None

    @model_validator(mode="after")
    def consistent_instrument(self) -> Self:
        if self.company_code and self.instrument not in (None, f"KRX:{self.company_code}"):
            raise ValueError("company_code and instrument disagree")
        return self

    @model_validator(mode="after")
    def ordered_dates(self) -> Self:
        if self.published_from and self.published_to and self.published_from > self.published_to:
            raise ValueError("published_from must not be after published_to")
        return self


class CitationDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_id: str = Field(min_length=1, max_length=64)
    quote: str = Field(min_length=4, max_length=400)


class AnswerDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["answered", "insufficient_evidence"]
    answer: str = Field(max_length=6000)
    citations: list[CitationDraft] = Field(default_factory=list, max_length=10)


class EventSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_ids: list[str] = Field(max_length=20)


class ResolvedQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=2000)


class Citation(BaseModel):
    chunk_id: str
    report_id: str
    publisher: str
    published_at: date
    page: int | None
    source_url: str
    quote: str
    locator: str | None = None


class Answer(BaseModel):
    status: Literal["answered", "insufficient_evidence"]
    answer: str
    citations: list[Citation]
    request_id: UUID
    market_moves: list[MarketMove] = []
    move_averages: list[MoveAverage] = []


class SourceReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    chunk_id: str = Field(min_length=1, max_length=64)
    quote_index: int = Field(ge=0, le=29)


class ReferencedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["answered", "insufficient_evidence"]
    answer: str = Field(max_length=6000)
    citations: list[SourceReference] = Field(default_factory=list, max_length=10)
