from pathlib import Path
from typing import LiteralString, cast

import psycopg

from economy_flow_rag.database import migrate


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


async def test_upgrade_preserves_existing_conversations(empty_schema: str) -> None:
    folder = Path(__file__).parents[1] / "migrations"
    async with await psycopg.AsyncConnection.connect(empty_schema, autocommit=True) as connection:
        await connection.execute("CREATE TABLE schema_migrations (name text PRIMARY KEY)")
        for name in ("001_reports.sql", "002_conversations.sql", "003_pending_request.sql"):
            await connection.execute(cast(LiteralString, cast(object, (folder / name).read_text())))
            await connection.execute("INSERT INTO schema_migrations VALUES (%s)", (name,))
        await connection.execute(
            "INSERT INTO threads(id, user_id) VALUES (gen_random_uuid(), 'alice')"
        )
    await migrate(empty_schema)
    assert len(await applied(empty_schema)) == len(list(folder.glob("*.sql")))
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute("SELECT user_id FROM threads")
        assert await cursor.fetchall() == [("alice",)]
