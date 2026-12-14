from datetime import date
from typing import Any

from economy import FakeModels, document

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import publish_document
from economy_flow_rag.documents import Instrument
from economy_flow_rag.retrieval import any_term_query, retrieve
from economy_flow_rag.workflow_state import serialize_evidence

APPLE = Instrument(market="US", symbol="AAPL")
SAMSUNG = Instrument(market="KRX", symbol="005930")


async def urls(dsn: str, query: str = "금리 rate", **filters: Any) -> set[str]:
    return {item.source_url for item in await retrieve(dsn, FakeModels(), query, **filters)}


async def seed(dsn: str) -> tuple[str, str]:
    await migrate(dsn)
    korean = document("기준금리를 동결했다.", instruments=[SAMSUNG])
    english = document(
        "The Committee kept the policy rate unchanged.",
        source_url="https://www.sec.gov/a.htm",
        source_type="edgar",
        provider="sec",
        language="en",
        publisher="Apple Inc.",
        title="Apple 10-Q",
        published_at=date(2026, 3, 1),
        instruments=[APPLE],
    )
    for item in (korean, english):
        await publish_document(dsn, FakeModels(), item)
    return korean.source_url, english.source_url


async def test_mixed_language_search_and_filters(empty_schema: str) -> None:
    korean, english = await seed(empty_schema)
    assert await urls(empty_schema) == {korean, english}
    assert await urls(empty_schema, source_types=["edgar"]) == {english}
    assert await urls(empty_schema, instrument="US:AAPL") == {english}
    assert await urls(empty_schema, company_code="005930") == {korean}
    assert await urls(empty_schema, published_to=date(2026, 1, 31)) == {korean}
    assert await urls(empty_schema, published_from=date(2026, 4, 1)) == set()
    (found,) = await retrieve(
        empty_schema, FakeModels(), "What is the policy rate?", source_types=["edgar"]
    )
    assert (found.language, found.page, found.locator) == ("en", None, "section 1")
    assert found.instruments == ["US:AAPL"] and found.report_id == found.document_version_id
    assert serialize_evidence(found).get("source_type") == "edgar"
    assert await retrieve(empty_schema, FakeModels("other"), "금리") == []
    assert any_term_query("what is the policy rate") == "policy or rate"


async def test_only_the_latest_ready_version_is_searched(empty_schema: str) -> None:
    await seed(empty_schema)
    revised = document("기준금리를 인하했다.", instruments=[SAMSUNG])
    failing = FakeModels()
    failing.fails = True
    try:
        await publish_document(empty_schema, failing, revised)
    except RuntimeError:
        pass
    old = await retrieve(empty_schema, FakeModels(), "금리", company_code="005930")
    assert [item.content for item in old] == ["기준금리를 동결했다."]
    await publish_document(empty_schema, FakeModels(), revised)
    new = await retrieve(empty_schema, FakeModels(), "금리", company_code="005930")
    assert [item.content for item in new] == ["기준금리를 인하했다."]


async def test_content_that_returns_to_an_earlier_version_is_searched_again(
    empty_schema: str,
) -> None:
    await migrate(empty_schema)
    first = await publish_document(empty_schema, FakeModels(), document("동결했다."))
    await publish_document(empty_schema, FakeModels(), document("인하했다."))
    again = await publish_document(empty_schema, FakeModels(), document("동결했다."))
    assert again.version_id == first.version_id and not again.created
    found = await retrieve(empty_schema, FakeModels(), "금리")
    assert [item.content for item in found] == ["동결했다."]


async def test_reranker_receives_the_title_before_the_content(empty_schema: str) -> None:
    await seed(empty_schema)
    seen: list[list[str]] = []

    class Recording(FakeModels):
        async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]:
            seen.append(documents)
            return await super().rerank(query, documents)

    await retrieve(empty_schema, Recording(), "금리", company_code="005930")
    assert seen == [["통화정책방향\n기준금리를 동결했다."]]
