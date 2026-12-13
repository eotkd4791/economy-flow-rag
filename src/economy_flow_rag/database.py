from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hashlib import sha256
from pathlib import Path
from typing import Any, LiteralString, cast
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import DictRow, dict_row
from psycopg.types.json import Jsonb

from economy_flow_rag.models import MessageInput, Preferences


class ConflictError(Exception):
    pass


class NotFoundError(Exception):
    pass


async def migrate(dsn: str) -> None:
    folder = Path(__file__).parent / "migrations"
    if not folder.exists():
        folder = Path(__file__).resolve().parents[2] / "migrations"
    async with await psycopg.AsyncConnection.connect(dsn, autocommit=True) as connection:
        await connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations (name text PRIMARY KEY)"
        )
        for path in sorted(folder.glob("*.sql")):
            async with connection.transaction():
                await connection.execute("SELECT pg_advisory_xact_lock(190831)")
                found = await connection.execute(
                    "SELECT 1 FROM schema_migrations WHERE name = %s", (path.name,)
                )
                if await found.fetchone():
                    continue
                migration: object = path.read_text()
                await connection.execute(cast(LiteralString, migration))
                await connection.execute(
                    "INSERT INTO schema_migrations(name) VALUES (%s)", (path.name,)
                )


def request_hash(message: MessageInput) -> str:
    """Requests without the newer filters keep their original hash, so old retries still match."""
    added = {"source_types", "instrument", "issue_id"}
    if all(getattr(message, name) is None for name in added):
        payload = message.model_dump_json(exclude=added)
    else:
        payload = "v2:" + message.model_dump_json()
    return sha256(payload.encode()).hexdigest()


class Database:
    def __init__(self, dsn: str):
        self.dsn = dsn

    async def create_thread(self, user_id: str) -> str:
        identifier = str(uuid4())
        async with await psycopg.AsyncConnection.connect(self.dsn) as connection:
            await connection.execute(
                "INSERT INTO threads(id,user_id) VALUES (%s,%s)", (identifier, user_id)
            )
        return identifier

    async def owns(self, thread_id: UUID | str, user_id: str) -> None:
        async with await psycopg.AsyncConnection.connect(self.dsn) as connection:
            cursor = await connection.execute(
                "SELECT 1 FROM threads WHERE id=%s AND user_id=%s", (thread_id, user_id)
            )
            if await cursor.fetchone() is None:
                raise NotFoundError("Thread not found")

    @asynccontextmanager
    async def thread_lock(self, thread_id: UUID | str, user_id: str) -> AsyncIterator[None]:
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as connection:
            cursor = await connection.execute(
                "SELECT pg_try_advisory_lock(hashtextextended(%s, 0))", (str(thread_id),)
            )
            row = await cursor.fetchone()
            if not row or not row[0]:
                raise ConflictError("Thread is busy; retry after the active request completes")
            try:
                await self.owns(thread_id, user_id)
                yield
            finally:
                await connection.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (str(thread_id),)
                )

    async def preferences(self, user_id: str) -> Preferences:
        async with await psycopg.AsyncConnection[DictRow].connect(
            self.dsn, row_factory=dict_row
        ) as connection:
            cursor = await connection.execute(
                "SELECT length,level FROM preferences WHERE user_id=%s", (user_id,)
            )
            row = await cursor.fetchone()
            return Preferences.model_validate(row) if row else Preferences()

    async def save_preferences(self, user_id: str, preference: Preferences) -> Preferences:
        async with await psycopg.AsyncConnection.connect(self.dsn) as connection:
            await connection.execute(
                "INSERT INTO preferences(user_id,length,level) VALUES (%s,%s,%s) "
                "ON CONFLICT(user_id) DO UPDATE SET length=excluded.length,level=excluded.level",
                (user_id, preference.length, preference.level),
            )
        return preference

    async def delete_preferences(self, user_id: str) -> None:
        async with await psycopg.AsyncConnection.connect(self.dsn) as connection:
            await connection.execute("DELETE FROM preferences WHERE user_id=%s", (user_id,))

    async def claim_request(self, thread_id: str, message: MessageInput) -> dict[str, Any] | None:
        payload_hash = request_hash(message)
        async with await psycopg.AsyncConnection[DictRow].connect(
            self.dsn, row_factory=dict_row
        ) as connection:
            cursor = await connection.execute(
                "SELECT payload_hash,status,response FROM message_requests "
                "WHERE thread_id=%s AND request_id=%s FOR UPDATE",
                (thread_id, message.request_id),
            )
            row = await cursor.fetchone()
            if row:
                if row["payload_hash"] != payload_hash:
                    raise ConflictError("Request ID was already used with a different payload")
                if row["status"] == "completed":
                    result: dict[str, Any] = row["response"]
                    return result
                raise ConflictError("Request outcome is unresolved; use the recovery command")
            unresolved = await connection.execute(
                "SELECT 1 FROM message_requests WHERE thread_id=%s "
                "AND status IN ('pending','failed') LIMIT 1",
                (thread_id,),
            )
            if await unresolved.fetchone():
                raise ConflictError("Recover the unresolved turn before starting a new request")
            await connection.execute(
                "INSERT INTO message_requests(thread_id,request_id,payload_hash,status,question) "
                "VALUES (%s,%s,%s,'pending',%s)",
                (thread_id, message.request_id, payload_hash, message.question),
            )
        return None

    async def turns(self, thread_id: UUID | str) -> list[dict[str, Any]]:
        async with await psycopg.AsyncConnection[DictRow].connect(
            self.dsn, row_factory=dict_row
        ) as connection:
            cursor = await connection.execute(
                "SELECT request_id::text AS request_id,question,response FROM message_requests "
                "WHERE thread_id=%s AND status='completed' ORDER BY created_at",
                (thread_id,),
            )
            return await cursor.fetchall()

    async def complete_request(
        self, thread_id: str, request_id: UUID | str, response: dict[str, Any]
    ) -> None:
        async with await psycopg.AsyncConnection.connect(self.dsn) as connection:
            await connection.execute(
                "UPDATE message_requests SET status='completed',response=%s "
                "WHERE thread_id=%s AND request_id=%s",
                (Jsonb(response), thread_id, request_id),
            )

    async def recover_request(
        self, thread_id: str, request_id: UUID, response: dict[str, Any] | None
    ) -> str:
        if response:
            await self.complete_request(thread_id, request_id, response)
            return "completed_from_checkpoint"
        async with await psycopg.AsyncConnection.connect(self.dsn) as connection:
            cursor = await connection.execute(
                "DELETE FROM message_requests WHERE thread_id=%s AND request_id=%s "
                "AND status IN ('pending','failed') RETURNING request_id",
                (thread_id, request_id),
            )
            removed = await cursor.fetchone()
        return "cleared_for_explicit_retry" if removed else "unchanged"

    async def delete_thread(self, thread_id: str) -> None:
        async with await psycopg.AsyncConnection.connect(self.dsn) as connection:
            await connection.execute("DELETE FROM threads WHERE id=%s", (thread_id,))
