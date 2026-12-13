"""Store a document version, then publish its search index only when every chunk is embedded."""

import asyncio
from typing import NamedTuple
from uuid import uuid4

import psycopg

from economy_flow_rag.documents import DocumentInput, save_document
from economy_flow_rag.ingestion import chunk_page
from economy_flow_rag.interfaces import DocumentEmbedder
from economy_flow_rag.retrieval import document_processing_version, tokenize, vector_literal


class Published(NamedTuple):
    version_id: str
    created: bool


async def publish_document(
    dsn: str, inference: DocumentEmbedder, document: DocumentInput
) -> Published:
    version_id, created = await save_document(dsn, document)
    processing = document_processing_version(inference)
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT 1 FROM document_indexes WHERE version_id=%s AND processing_version=%s",
            (version_id, processing),
        )
        if await cursor.fetchone():
            return Published(version_id, created)
    chunks = [
        (section.page, section.locator, text)
        for section in document.sections
        for text in chunk_page(section.text)
    ]
    embeddings: list[str] = []
    for offset in range(0, len(chunks), 16):
        batch = [text for _, _, text in chunks[offset : offset + 16]]
        vectors = await inference.embed_documents(batch)
        if len(vectors) != len(batch):
            raise ValueError("Embedding result count differs from input count")
        embeddings.extend(vector_literal(vector) for vector in vectors)
    search_texts = await asyncio.to_thread(
        lambda: [tokenize(f"{document.title} {text}") for _, _, text in chunks]
    )
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        index_id = uuid4()
        cursor = await connection.execute(
            "INSERT INTO document_indexes VALUES (%s,%s,%s,'ready') "
            "ON CONFLICT (version_id, processing_version) DO NOTHING RETURNING id",
            (index_id, version_id, processing),
        )
        if await cursor.fetchone():
            async with connection.cursor() as writer:
                await writer.executemany(
                    """INSERT INTO document_chunks
                    (id, index_id, ordinal, page, locator, content, search_text, embedding)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector)""",
                    [
                        (uuid4(), index_id, ordinal, page, locator, text, search_text, vector)
                        for ordinal, ((page, locator, text), search_text, vector) in enumerate(
                            zip(chunks, search_texts, embeddings, strict=True)
                        )
                    ],
                )
    return Published(version_id, created)


async def link_legacy_reports(dsn: str, version_id: str, raw_sha256: str) -> None:
    """Mark legacy reports built from the same PDF bytes as replaced by this version."""
    async with await psycopg.AsyncConnection.connect(dsn) as connection:
        await connection.execute(
            "INSERT INTO legacy_document_links(report_id, version_id) "
            "SELECT id, %s FROM reports WHERE sha256=%s "
            "ON CONFLICT (report_id) DO UPDATE SET version_id=excluded.version_id",
            (version_id, raw_sha256),
        )
