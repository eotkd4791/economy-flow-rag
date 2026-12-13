from pathlib import Path
from typing import LiteralString, cast

import psycopg
import pytest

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


VERSION_COLUMNS = (
    "(id, document_id, version_no, source_type, provider, language, title, publisher,"
    " published_at, collected_at, content_sha256, raw_sha256, parser_version, body)"
)


async def seed_version(connection: psycopg.AsyncConnection, number: int, source_type: str) -> None:
    document, version, index = (f"00000000-0000-0000-0000-0000000000{number}{n}" for n in "123")
    await connection.execute(
        "INSERT INTO documents VALUES (%s, %s)", (document, f"https://a.test/{number}")
    )
    await connection.execute(
        f"INSERT INTO document_versions {VERSION_COLUMNS} VALUES (%s, %s, 1, %s, 'p', 'ko', 't',"
        " 'p', '2026-01-01', now(), repeat('a', 64), repeat('b', 64), 'v', 'b')",
        (version, document, source_type),
    )
    await connection.execute(
        "INSERT INTO document_indexes VALUES (%s, %s, 'm', 'ready')", (index, version)
    )
    await connection.execute(
        "INSERT INTO document_chunks (id, index_id, ordinal, page, locator, content, search_text,"
        " embedding) VALUES (gen_random_uuid(), %s, 0, 1, 'p1', 'c', 'c', %s::vector)",
        (index, "[" + ",".join(["0"] * 768) + "]"),
    )


async def test_dropping_the_legacy_pdf_path_keeps_economy_rows_and_removes_pdf_rows(
    empty_schema: str,
) -> None:
    folder = Path(__file__).parents[1] / "migrations"
    async with await psycopg.AsyncConnection.connect(empty_schema, autocommit=True) as connection:
        await connection.execute("CREATE TABLE schema_migrations (name text PRIMARY KEY)")
        for path in sorted(folder.glob("*.sql"))[:8]:
            await connection.execute(cast(LiteralString, cast(object, path.read_text())))
            await connection.execute("INSERT INTO schema_migrations VALUES (%s)", (path.name,))
        await seed_version(connection, 1, "central_bank")
        await seed_version(connection, 2, "brokerage_pdf")
        await connection.execute(
            "INSERT INTO issues VALUES (gen_random_uuid(), 'k', '2026-01-01', 't', 'manual')"
        )
        await connection.execute(
            "INSERT INTO issue_documents SELECT i.id, v.id FROM issues i, document_versions v"
            " WHERE v.source_type = 'brokerage_pdf'"
        )
    await migrate(empty_schema)
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute(
            "SELECT (SELECT array_agg(source_type) FROM document_versions),"
            " (SELECT count(*) FROM documents),"
            " (SELECT count(*) FROM document_indexes), (SELECT count(*) FROM document_chunks),"
            " (SELECT count(*) FROM issue_documents),"
            " to_regclass(current_schema() || '.reports'),"
            " to_regclass(current_schema() || '.report_chunks'),"
            " to_regclass(current_schema() || '.legacy_document_links')"
        )
        assert await cursor.fetchone() == (["central_bank"], 1, 1, 1, 0, None, None, None)
        with pytest.raises(psycopg.errors.CheckViolation):
            await connection.execute(
                "INSERT INTO documents VALUES ('00000000-0000-0000-0000-000000000009', 'https://a.test/9')"
            )
            await connection.execute(
                f"INSERT INTO document_versions {VERSION_COLUMNS} SELECT gen_random_uuid(), id, 1,"
                " 'brokerage_pdf', 'p', 'ko', 't', 'p', '2026-01-01', now(), repeat('a', 64),"
                " repeat('b', 64), 'v', 'b' FROM documents WHERE source_url = 'https://a.test/9'"
            )
