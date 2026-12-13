from datetime import date
from typing import Any

import psycopg
from economy import FakeModels, document

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import link_legacy_reports, publish_document
from economy_flow_rag.documents import Instrument
from economy_flow_rag.retrieval import any_term_query, processing_version, retrieve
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


async def test_bridged_report_is_replaced_only_by_a_ready_index(empty_schema: str) -> None:
    await migrate(empty_schema)
    bridged = document(
        "메모리 전망이다.",
        source_url="https://www.hanaw.com/a.pdf",
        source_type="brokerage_pdf",
        provider="hana",
        instruments=[SAMSUNG],
    )
    vector = "[1" + ",0" * 767 + "]"
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute(
            "INSERT INTO reports (id, sha256, processing_version, title, company_code,"
            " publisher, published_at, source_url, status) VALUES (gen_random_uuid(), %s, %s,"
            " 't', '005930', 'p', '2026-01-30', %s, 'ready') RETURNING id",
            (bridged.raw_sha256, processing_version(FakeModels()), bridged.source_url),
        )
        report = await cursor.fetchone()
        assert report
        await connection.execute(
            "INSERT INTO report_chunks (id, report_id, page, ordinal, content, search_text,"
            " embedding) VALUES (gen_random_uuid(), %s, 1, 0, '기존 청크', '기존', %s::vector)",
            (report[0], vector),
        )
    failing = FakeModels()
    failing.fails = True
    try:
        await publish_document(empty_schema, failing, bridged)
    except RuntimeError:
        pass
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute("SELECT id::text FROM document_versions")
        row = await cursor.fetchone()
        assert row
    await link_legacy_reports(empty_schema, row[0], bridged.raw_sha256)
    only_legacy = await retrieve(empty_schema, FakeModels(), "전망")
    assert [item.content for item in only_legacy] == ["기존 청크"]
    await publish_document(empty_schema, FakeModels(), bridged)
    replaced = await retrieve(empty_schema, FakeModels(), "전망")
    assert [item.content for item in replaced] == ["메모리 전망이다."]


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
