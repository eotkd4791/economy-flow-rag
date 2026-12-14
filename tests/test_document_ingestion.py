import psycopg
import pytest
from economy import FakeModels, document

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import chunk_page, publish_document


async def counts(dsn: str) -> tuple[int, int]:
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT (SELECT count(*) FROM document_versions),"
            " (SELECT count(*) FROM document_indexes)"
        )
        row = await cursor.fetchone()
    assert row
    return row[0], row[1]


async def test_index_is_published_only_after_every_embedding(empty_schema: str) -> None:
    await migrate(empty_schema)
    models = FakeModels()
    models.fails = True
    long_document = document("기준금리를 동결했다.\n" * 200)
    with pytest.raises(RuntimeError):
        await publish_document(empty_schema, models, long_document)
    assert await counts(empty_schema) == (1, 0)
    models.fails = False
    retried = await publish_document(empty_schema, models, long_document)
    assert not retried.created and await counts(empty_schema) == (1, 1)
    calls = models.calls
    await publish_document(empty_schema, models, long_document)
    assert models.calls == calls
    await publish_document(empty_schema, FakeModels("other-model"), long_document)
    assert await counts(empty_schema) == (1, 2)
    revised = await publish_document(empty_schema, models, document("금리를 인하했다."))
    assert revised.created and await counts(empty_schema) == (2, 3)
    assert set(models.titles) == {long_document.title}


def test_page_chunks_preserve_table_header_and_never_cross_pages() -> None:
    text = "도표 1. 실적 전망 (단위: 조원)\n항목 2025F 2026F\n" + "매출액 300 400\n" * 100
    chunks = chunk_page(text)
    assert len(chunks) > 1
    assert all(len(chunk) <= 1800 for chunk in chunks)
    assert all("단위: 조원" in chunk and "2025F 2026F" in chunk for chunk in chunks)
    assert all("매출액 300 400" in chunk for chunk in chunks)


def test_revised_and_previous_tables_keep_their_own_headings() -> None:
    text = (
        "도표 1. 실적 추정 수정 후 (단위: 조원)\n항목 2025F 2026F\n"
        + "매출액 300 400\n" * 100
        + "도표 2. 실적 추정 수정 전 (단위: 조원)\n항목 2025F 2026F\n"
        + "매출액 200 300\n" * 100
    )
    chunks = chunk_page(text)
    revised = [chunk for chunk in chunks if "수정 후" in chunk]
    previous = [chunk for chunk in chunks if "수정 전" in chunk]
    assert revised and previous
    assert all("매출액 200 300" not in chunk for chunk in revised)
    assert all("매출액 300 400" not in chunk for chunk in previous)
