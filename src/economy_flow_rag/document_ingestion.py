"""Store a document version, then publish its search index only when every chunk is embedded."""

import asyncio
import re
from typing import NamedTuple
from uuid import uuid4

import psycopg

from economy_flow_rag.documents import DocumentInput, save_document
from economy_flow_rag.interfaces import DocumentEmbedder
from economy_flow_rag.retrieval import document_processing_version, tokenize, vector_literal


def chunk_page(text: str) -> list[str]:
    sections = re.split(r"(?=^(?:도표|표)\s*\d+[. :])", text, flags=re.MULTILINE)
    return [chunk for section in sections for chunk in _chunk_section(section)]


def _chunk_section(text: str) -> list[str]:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return []
    header_lines = [
        line
        for line in lines[:14]
        if "단위" in line
        or re.search(r"20\d{2}[FP]", line)
        or re.match(r"^(?:도표|표)\s*\d+", line)
        or re.search(r"\((?:십억원|조원|백만원)\)", line)
    ]
    prefix = "\n".join(header_lines)[:800]
    body = "\n".join(lines)
    chunks = []
    start = 0
    while start < len(body):
        end = min(start + 800, len(body))
        if end < len(body):
            boundary = body.rfind("\n", start + 400, end)
            if boundary > start:
                end = boundary
        content = body[start:end].strip()
        if content:
            if prefix and not content.startswith(prefix):
                content = prefix + "\n" + content
            chunks.append(content)
        if end == len(body):
            break
        overlap_start = max(start + 1, end - 100)
        boundary = body.find("\n", overlap_start, end)
        start = boundary + 1 if boundary >= 0 else overlap_start
    return chunks


async def _embed(inference: DocumentEmbedder, title: str, texts: list[str]) -> list[str]:
    embeddings: list[str] = []
    for offset in range(0, len(texts), 16):
        batch = texts[offset : offset + 16]
        vectors = await inference.embed_documents(title, batch)
        if len(vectors) != len(batch):
            raise ValueError("Embedding result count differs from input count")
        embeddings.extend(vector_literal(vector) for vector in vectors)
    return embeddings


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
    embeddings = await _embed(inference, document.title, [text for _, _, text in chunks])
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
