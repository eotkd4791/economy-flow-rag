from datetime import date
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from economy_flow_rag.policy_transport import PolicyTransport
from economy_flow_rag.sources import SourceError
from economy_flow_rag.sources.manual import ManualMetadata, collect_link, parse_manual

RAW = (Path(__file__).parent / "fixtures/economy/manual/post.html").read_bytes()
URL = "https://blog.naver.com/someone/1"


def metadata(**changes: Any) -> ManualMetadata:
    return ManualMetadata.model_validate(
        {"terms_reviewed": True, "publisher": "작성자", "instruments": [], **changes}
    )


def test_parses_body_sections_and_metadata() -> None:
    result = parse_manual(RAW, URL, metadata())
    assert (result.title, result.language, result.published_at) == (
        "환율 상승 점검",
        "ko",
        date(2026, 2, 3),
    )
    assert [item.locator for item in result.sections] == [
        "section 1: 환율 상승 점검",
        "section 2: 수입 물가",
    ]
    assert "1,480원" in result.body
    for noise in ("광고", "alert", "저작권"):
        assert noise not in result.body


def test_date_and_terms_review_are_required() -> None:
    undated = RAW.replace(b"article:published_time", b"ignored")
    with pytest.raises(SourceError, match="published_at"):
        parse_manual(undated, URL, metadata())
    assert parse_manual(undated, URL, metadata(published_at="2026-02-04")).published_at.day == 4
    with pytest.raises(ValidationError):
        metadata(terms_reviewed=False)


async def test_requests_exactly_the_given_link() -> None:
    seen: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(f"https://{request.headers['host']}{request.url.path}")
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, content=RAW, headers={"content-type": "text/html"})

    transport = PolicyTransport(
        httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        resolve=lambda host, port: [(None, None, None, None, ("93.184.216.34", port))],
    )

    async def no_sleep(seconds: float) -> None:
        return None

    transport.sleep = no_sleep
    await collect_link(transport, URL, metadata())
    assert seen == ["https://blog.naver.com/robots.txt", URL]
