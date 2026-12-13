import re

from pydantic import ValidationError

from economy_flow_rag.domain import Evidence
from economy_flow_rag.models import AnswerDraft
from economy_flow_rag.workflow_state import ValidatedAnswer, ValidatedCitation

ABSTENTION = "수집된 리포트에서 질문에 답할 충분한 근거를 확인하지 못했습니다."


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def validate_answer(draft: object, evidence: list[Evidence]) -> ValidatedAnswer | None:
    try:
        parsed = AnswerDraft.model_validate(draft)
    except ValidationError:
        return None
    if parsed.status == "insufficient_evidence":
        return {"status": "insufficient_evidence", "answer": ABSTENTION, "citations": []}
    if not parsed.answer.strip() or not parsed.citations:
        return None
    sources = {item.chunk_id: item for item in evidence}
    citations: list[ValidatedCitation] = []
    for citation in parsed.citations:
        source = sources.get(citation.chunk_id)
        if (
            not source
            or len(normalize(citation.quote)) < 4
            or normalize(citation.quote) not in normalize(source.content)
        ):
            return None
        validated: ValidatedCitation = {
            "chunk_id": source.chunk_id,
            "report_id": source.report_id,
            "publisher": source.publisher,
            "published_at": source.published_at.isoformat(),
            "page": source.page,
            "source_url": source.source_url,
            "quote": citation.quote,
        }
        if source.locator is not None:
            validated["locator"] = source.locator
        citations.append(validated)
    referenced = set(re.findall(r"\[([^\[\]]+)\]", parsed.answer))
    if not referenced.issubset({item.chunk_id for item in parsed.citations}):
        return None
    markers = " ".join(
        f"[{identifier}]"
        for identifier in dict.fromkeys(item.chunk_id for item in parsed.citations)
        if f"[{identifier}]" not in parsed.answer
    )
    answer = f"{parsed.answer} {markers}".strip()
    return {"status": "answered", "answer": answer, "citations": citations}
