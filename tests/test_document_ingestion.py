import psycopg
import pytest
from economy import FakeModels, document

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import publish_document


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
