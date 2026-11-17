from datetime import date
from uuid import uuid4

import pytest
from pydantic import ValidationError

from stock_rag.models import MessageInput
from stock_rag.workflow import validate_answer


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

    from stock_rag.retrieval import Evidence

    evidence = Evidence(
        chunk_id="c",
        report_id="r",
        title="리포트",
        company_code="005930",
        publisher="하나증권",
        published_at=date(2026, 1, 30),
        page=1,
        source_url="https://www.hanaw.com/source.pdf",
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
