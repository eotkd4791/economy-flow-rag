import psycopg

from stock_rag.database import migrate


async def applied(dsn: str) -> list[str]:
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute("SELECT name FROM schema_migrations ORDER BY name")
        return [row[0] for row in await cursor.fetchall()]


async def test_migrations_are_repeatable(empty_schema: str) -> None:
    await migrate(empty_schema)
    first = await applied(empty_schema)
    await migrate(empty_schema)
    assert await applied(empty_schema) == first
    assert first[:3] == ["001_reports.sql", "002_conversations.sql", "003_pending_request.sql"]
