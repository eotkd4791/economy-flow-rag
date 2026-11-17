import asyncio
import math
from collections import defaultdict
from datetime import date
from functools import lru_cache
from typing import Protocol

import psycopg
from kiwipiepy import Kiwi
from psycopg.rows import DictRow, dict_row
from pydantic import BaseModel


class Inference(Protocol):
    fingerprint: str

    async def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    async def embed_query(self, text: str) -> list[float]: ...

    async def rerank(self, query: str, documents: list[str]) -> list[tuple[int, float]]: ...


class Evidence(BaseModel):
    chunk_id: str
    report_id: str
    title: str
    company_code: str
    publisher: str
    published_at: date
    page: int
    source_url: str
    content: str
    score: float = 0.0


def processing_version(inference: Inference) -> str:
    return f"pdf-page-table-800-overlap100-kiwi-v1:{inference.fingerprint}"


@lru_cache(maxsize=1)
def _kiwi() -> Kiwi:
    return Kiwi(num_workers=1)


def tokenize(text: str) -> str:
    return " ".join(
        token.form.lower()
        for token in _kiwi().tokenize(text)
        if token.tag.startswith(("N", "V", "SL", "SN", "SH"))
    )


def vector_literal(vector: list[float]) -> str:
    if len(vector) != 768 or not all(math.isfinite(value) for value in vector):
        raise ValueError("Expected a finite 768-dimensional embedding")
    if sum(value * value for value in vector) < 1e-12:
        raise ValueError("Embedding must not be zero")
    return "[" + ",".join(str(float(value)) for value in vector) + "]"


def reciprocal_rank_fusion(rankings: list[list[str]]) -> list[tuple[str, float]]:
    scores: dict[str, float] = defaultdict(float)
    for ranking in rankings:
        for rank, key in enumerate(dict.fromkeys(ranking), start=1):
            scores[key] += 1 / (60 + rank)
    return sorted(scores.items(), key=lambda item: (-item[1], item[0]))


async def retrieve(
    dsn: str,
    inference: Inference,
    query: str,
    company_code: str | None = None,
    published_from: date | None = None,
    published_to: date | None = None,
) -> list[Evidence]:
    if not query.strip() or len(query) > 2000:
        raise ValueError("Query must contain 1 to 2000 characters")
    if published_from and published_to and published_from > published_to:
        raise ValueError("Publication date range is reversed")
    embedding = vector_literal(await inference.embed_query(query))
    terms = await asyncio.to_thread(tokenize, query)
    filters = """
        r.status = 'ready' AND r.processing_version = %s
        AND (%s::text IS NULL OR r.company_code = %s)
        AND (%s::date IS NULL OR r.published_at >= %s)
        AND (%s::date IS NULL OR r.published_at <= %s)
    """
    parameters = (
        processing_version(inference),
        company_code,
        company_code,
        published_from,
        published_from,
        published_to,
        published_to,
    )
    columns = """
        c.id::text AS chunk_id, r.id::text AS report_id, r.title, r.company_code,
        r.publisher, r.published_at, c.page, r.source_url, c.content
    """
    async with await psycopg.AsyncConnection[DictRow].connect(
        dsn, row_factory=dict_row
    ) as connection:
        await connection.execute("SET LOCAL statement_timeout = '10s'")
        vector_rows = await (
            await connection.execute(
                f"""SELECT {columns} FROM report_chunks c JOIN reports r ON r.id = c.report_id
                WHERE {filters} ORDER BY c.embedding <=> %s::vector, c.id LIMIT 40""",
                (*parameters, embedding),
            )
        ).fetchall()
        keyword_rows = await (
            await connection.execute(
                f"""SELECT {columns} FROM report_chunks c JOIN reports r ON r.id = c.report_id
                WHERE {filters} AND c.search_vector @@ plainto_tsquery('simple', %s)
                ORDER BY ts_rank_cd(c.search_vector, plainto_tsquery('simple', %s)) DESC,
                c.id LIMIT 40""",
                (*parameters, terms, terms),
            )
        ).fetchall()
    candidates = {
        row["chunk_id"]: Evidence.model_validate(row) for row in [*vector_rows, *keyword_rows]
    }
    fused = reciprocal_rank_fusion(
        [
            [row["chunk_id"] for row in vector_rows],
            [row["chunk_id"] for row in keyword_rows],
        ]
    )[:20]
    if not fused:
        return []
    ordered = [candidates[key] for key, _ in fused]
    rankings = await inference.rerank(query, [item.content for item in ordered])
    seen: set[int] = set()
    result = []
    for index, score in rankings:
        if index in seen or not 0 <= index < len(ordered) or not math.isfinite(score):
            raise ValueError("Reranker returned an invalid candidate ranking")
        seen.add(index)
        result.append(ordered[index].model_copy(update={"score": score}))
    return sorted(result, key=lambda item: -item.score)[:5]
