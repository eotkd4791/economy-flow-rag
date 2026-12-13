"""A dated event linked to document versions and instruments; never inferred by a model."""

import re
from datetime import date
from typing import Literal, NamedTuple
from uuid import uuid4

import psycopg
from psycopg.rows import DictRow, dict_row

from economy_flow_rag.documents import DocumentInput, Instrument


class Issue(NamedTuple):
    id: str
    title: str
    occurred_on: date
    instruments: list[str]


def disclosure_key(document: DocumentInput) -> str | None:
    """The filing's receipt or accession number, which only disclosures carry."""
    if document.source_type == "dart":
        found = re.search(r"rcpNo=(\d+)", document.source_url)
    elif document.source_type == "edgar":
        found = re.search(r"/data/\d+/(\d{18})/", document.source_url)
    else:
        return None
    return f"{document.provider}:{found.group(1)}" if found else None


async def link_issue(
    dsn: str,
    *,
    issue_key: str,
    occurred_on: date,
    title: str,
    origin: Literal["disclosure", "config", "manual"],
    version_id: str,
    instruments: list[Instrument],
) -> str:
    """Create the issue once, then add documents and instruments; config corrects date and title."""
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "INSERT INTO issues(id, issue_key, occurred_on, title, origin) "
            "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (issue_key) DO UPDATE SET "
            "occurred_on=CASE WHEN excluded.origin='config' "
            "THEN excluded.occurred_on ELSE issues.occurred_on END, "
            "title=CASE WHEN excluded.origin='config' "
            "THEN excluded.title ELSE issues.title END "
            "RETURNING id::text",
            (uuid4(), issue_key, occurred_on, title, origin),
        )
        row = await cursor.fetchone()
        assert row
        await connection.execute(
            "INSERT INTO issue_documents VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (row[0], version_id),
        )
        for instrument in instruments:
            found = await connection.execute(
                "INSERT INTO instruments(id, market, symbol, name) VALUES (%s,%s,%s,%s) "
                "ON CONFLICT (market, symbol) DO UPDATE SET symbol=excluded.symbol RETURNING id",
                (uuid4(), instrument.market, instrument.symbol, instrument.name),
            )
            stored = await found.fetchone()
            assert stored
            await connection.execute(
                "INSERT INTO issue_instruments VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (row[0], stored[0]),
            )
    return row[0]


async def find_issues(
    dsn: str, *, issue_id: str | None = None, version_ids: list[str] | None = None
) -> list[Issue]:
    """One explicit issue, or the issues linked to the given document versions."""
    async with await psycopg.AsyncConnection[DictRow].connect(
        dsn, row_factory=dict_row
    ) as connection:
        cursor = await connection.execute(
            """SELECT s.id::text, s.title, s.occurred_on,
            array_agg(i.market || ':' || i.symbol ORDER BY i.market, i.symbol) AS instruments
            FROM issues s JOIN issue_instruments x ON x.issue_id=s.id
            JOIN instruments i ON i.id=x.instrument_id
            WHERE s.id = %s::uuid OR (%s::uuid IS NULL AND EXISTS (SELECT 1 FROM issue_documents d
                WHERE d.issue_id=s.id AND d.version_id = ANY(%s::uuid[])))
            GROUP BY s.id ORDER BY s.occurred_on DESC, s.id LIMIT 3""",
            (issue_id, issue_id, version_ids or []),
        )
        return [Issue(**row) for row in await cursor.fetchall()]
