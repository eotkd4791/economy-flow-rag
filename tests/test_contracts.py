from datetime import date
from uuid import uuid4

import pytest
from pydantic import ValidationError

from economy_flow_rag.domain import Evidence
from economy_flow_rag.interfaces import DocumentEmbedder
from economy_flow_rag.models import MessageInput
from economy_flow_rag.retrieval import document_processing_version
from economy_flow_rag.workflow import validate_answer
from economy_flow_rag.workflow_state import serialize_evidence


class DocumentsOnly:
    @property
    def fingerprint(self) -> str:
        return "documents-v1"

    async def embed_documents(self, title: str, texts: list[str]) -> list[list[float]]:
        return [[float(len(text))] for text in texts]


def test_document_embedder_contract_does_not_require_search_methods():
    embedder: DocumentEmbedder = DocumentsOnly()
    assert (
        document_processing_version(embedder)
        == "doc-section-800-overlap100-kiwi-v2-title:documents-v1"
    )


def test_reversed_report_dates_rejected():
    with pytest.raises(ValidationError):
        MessageInput(
            request_id=uuid4(),
            question="실적은?",
            published_from=date(2026, 2, 1),
            published_to=date(2026, 1, 1),
        )


def test_answer_with_invented_source_is_rejected():
    assert (
        validate_answer(
            {
                "status": "answered",
                "answer": "이익 증가",
                "citations": [{"chunk_id": "invented", "quote": "이익 증가"}],
            },
            [],
        )
        is None
    )


def test_abstention_does_not_carry_unverified_facts():
    result = validate_answer(
        {"status": "insufficient_evidence", "answer": "주가는 내일 50% 상승한다", "citations": []},
        [],
    )
    assert result is not None
    assert "50%" not in result["answer"]


def test_whitespace_only_quote_cannot_ground_an_answer():
    from datetime import date

    evidence = Evidence(
        chunk_id="c",
        report_id="r",
        title="리포트",
        company_code="005930",
        publisher="예시기관",
        published_at=date(2026, 1, 30),
        page=1,
        source_url="https://example.org/sample.pdf",
        content="매출은 10억원이다.",
    )
    assert (
        validate_answer(
            {
                "status": "answered",
                "answer": "매출은 999억원이다. [c]",
                "citations": [{"chunk_id": "c", "quote": "    "}],
            },
            [evidence],
        )
        is None
    )


def test_html_citation_has_a_locator_and_no_page():
    evidence = Evidence(
        chunk_id="c",
        report_id="v",
        title="FOMC statement",
        company_code=None,
        publisher="Federal Reserve",
        published_at=date(2026, 1, 28),
        page=None,
        locator="section 1",
        source_url="https://www.federalreserve.gov/a.htm",
        content="The Committee decided to maintain the target range.",
    )
    result = validate_answer(
        {
            "status": "answered",
            "answer": "동결했다.",
            "citations": [{"chunk_id": "c", "quote": "maintain the target range"}],
        },
        [evidence],
    )
    assert result is not None
    assert result["citations"][0]["page"] is None
    assert result["citations"][0].get("locator") == "section 1"
    assert serialize_evidence(evidence).get("locator") == "section 1"
    legacy = evidence.model_copy(update={"locator": None, "page": 2})
    assert "locator" not in serialize_evidence(legacy)
