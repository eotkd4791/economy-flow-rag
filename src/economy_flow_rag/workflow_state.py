from typing import Any, Literal, NotRequired, TypedDict

from economy_flow_rag.domain import Evidence, HistoryMessage
from economy_flow_rag.models import AnswerDraft, MessageInput, Preferences


class MessagePayload(TypedDict):
    request_id: str
    question: str
    company_code: str | None
    published_from: str | None
    published_to: str | None
    source_types: NotRequired[list[str]]
    instrument: NotRequired[str]
    issue_id: NotRequired[str]


class PreferencesPayload(TypedDict):
    length: Literal["short", "normal", "detailed"]
    level: Literal["beginner", "standard"]


class EvidencePayload(TypedDict):
    chunk_id: str
    report_id: str
    title: str
    company_code: str | None
    publisher: str
    published_at: str
    page: int | None
    source_url: str
    content: str
    score: float
    locator: NotRequired[str]
    document_version_id: NotRequired[str]
    source_type: NotRequired[str]
    language: NotRequired[str]
    instruments: NotRequired[list[str]]


class DraftCitation(TypedDict):
    chunk_id: str
    quote: str


class DraftPayload(TypedDict):
    status: Literal["answered", "insufficient_evidence"]
    answer: str
    citations: list[DraftCitation]


class ValidatedCitation(TypedDict):
    chunk_id: str
    report_id: str
    publisher: str
    published_at: str
    page: int | None
    source_url: str
    quote: str
    locator: NotRequired[str]


class ValidatedAnswer(TypedDict):
    status: Literal["answered", "insufficient_evidence"]
    answer: str
    citations: list[ValidatedCitation]


class AnswerPayload(ValidatedAnswer):
    request_id: str
    market_moves: NotRequired[list[dict[str, Any]]]
    move_averages: NotRequired[list[dict[str, Any]]]


class EmptyPayload(TypedDict):
    pass


class TurnInput(TypedDict):
    question: str
    as_of: str
    message: MessagePayload
    preferences: PreferencesPayload
    history: NotRequired[list[HistoryMessage]]


class State(TurnInput):
    query: str
    evidence: list[EvidencePayload]
    draft: DraftPayload | EmptyPayload
    response: AnswerPayload | EmptyPayload
    completed_request: NotRequired[str]


class StateUpdate(TypedDict, total=False):
    query: str
    evidence: list[EvidencePayload]
    draft: DraftPayload | EmptyPayload
    response: AnswerPayload | EmptyPayload
    history: list[HistoryMessage]
    completed_request: str


def serialize_message(message: MessageInput) -> MessagePayload:
    payload: MessagePayload = {
        "request_id": str(message.request_id),
        "question": message.question,
        "company_code": message.company_code,
        "published_from": message.published_from.isoformat() if message.published_from else None,
        "published_to": message.published_to.isoformat() if message.published_to else None,
    }
    if message.source_types is not None:
        payload["source_types"] = list(message.source_types)
    if message.instrument is not None:
        payload["instrument"] = message.instrument
    if message.issue_id is not None:
        payload["issue_id"] = str(message.issue_id)
    return payload


def serialize_preferences(preferences: Preferences) -> PreferencesPayload:
    return {"length": preferences.length, "level": preferences.level}


def serialize_evidence(evidence: Evidence) -> EvidencePayload:
    payload: EvidencePayload = {
        "chunk_id": evidence.chunk_id,
        "report_id": evidence.report_id,
        "title": evidence.title,
        "company_code": evidence.company_code,
        "publisher": evidence.publisher,
        "published_at": evidence.published_at.isoformat(),
        "page": evidence.page,
        "source_url": evidence.source_url,
        "content": evidence.content,
        "score": evidence.score,
    }
    if evidence.locator is not None:
        payload["locator"] = evidence.locator
    if evidence.document_version_id is not None:
        payload["document_version_id"] = evidence.document_version_id
        payload["instruments"] = list(evidence.instruments)
    if evidence.source_type is not None:
        payload["source_type"] = evidence.source_type
    if evidence.language is not None:
        payload["language"] = evidence.language
    return payload


def serialize_draft(draft: AnswerDraft) -> DraftPayload:
    return {
        "status": draft.status,
        "answer": draft.answer,
        "citations": [
            {"chunk_id": citation.chunk_id, "quote": citation.quote} for citation in draft.citations
        ],
    }
