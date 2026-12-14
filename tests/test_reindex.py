from typing import Any, LiteralString

import psycopg
import pytest
from economy import FakeModels, document

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import publish_document, reindex_documents
from economy_flow_rag.retrieval import retrieve

BODY = "기준금리를 동결했다.\n" * 200


async def rows(dsn: str, query: LiteralString) -> list[tuple[Any, ...]]:
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        return await (await connection.execute(query)).fetchall()


CHUNKS = (
    "SELECT x.processing_version, c.ordinal, c.page, c.locator, c.content, c.search_text"
    " FROM document_chunks c JOIN document_indexes x ON x.id = c.index_id ORDER BY 1, 2"
)


async def test_reindex_copies_chunks_under_the_current_version_once(empty_schema: str) -> None:
    await migrate(empty_schema)
    await publish_document(empty_schema, FakeModels("old-model"), document(BODY))
    before = await rows(empty_schema, CHUNKS)
    current = FakeModels("new-model")

    first = await reindex_documents(empty_schema, current)

    after = await rows(empty_schema, CHUNKS)
    old = [row for row in after if row[0].endswith("old-model")]
    new = [row for row in after if row[0].endswith("new-model")]
    assert old == before
    assert [row[1:] for row in new] == [row[1:] for row in old]
    assert (first.versions, first.chunks) == (1, len(new)) and len(new) > 1
    assert set(current.titles) == {"통화정책방향"}
    calls = current.calls
    second = await reindex_documents(empty_schema, current)
    assert (second.versions, second.chunks) == (0, 0) and current.calls == calls
    assert len(await rows(empty_schema, "SELECT 1 FROM document_indexes")) == 2


async def test_reindex_leaves_no_index_when_embedding_fails(empty_schema: str) -> None:
    await migrate(empty_schema)
    await publish_document(empty_schema, FakeModels("old-model"), document(BODY))
    failing = FakeModels("new-model")
    failing.fails = True
    with pytest.raises(RuntimeError):
        await reindex_documents(empty_schema, failing)
    assert len(await rows(empty_schema, "SELECT 1 FROM document_indexes")) == 1


async def test_reindex_only_indexes_the_newest_version_of_a_document(empty_schema: str) -> None:
    await migrate(empty_schema)
    old = FakeModels("old-model")
    await publish_document(empty_schema, old, document("기준금리를 인상했다."))
    await publish_document(empty_schema, old, document("기준금리를 인하했다."))
    current = FakeModels("new-model")

    result = await reindex_documents(empty_schema, current)

    assert result.versions == 1
    indexed = await rows(
        empty_schema,
        "SELECT v.current_seq FROM document_indexes x JOIN document_versions v"
        " ON v.id = x.version_id WHERE x.processing_version LIKE '%new-model'",
    )
    assert indexed == [(2,)]
    found = await retrieve(empty_schema, current, "기준금리")
    assert [item.content for item in found] == ["기준금리를 인하했다."]
