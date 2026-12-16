import asyncio
import math
from collections import defaultdict
from datetime import date
from functools import lru_cache
from typing import Protocol

import psycopg
from kiwipiepy import Kiwi
from psycopg.rows import DictRow, dict_row

from economy_flow_rag.domain import Evidence as Evidence
from economy_flow_rag.interfaces import (
    DocumentEmbedder,
    EmbeddingIdentity,
    Retriever,
    SearchInference,
)
from economy_flow_rag.models import MessageInput
from economy_flow_rag.relative_dates import previous_session, relative_range


class Inference(DocumentEmbedder, SearchInference, Protocol): ...


def document_processing_version(inference: EmbeddingIdentity) -> str:
    return f"doc-section-800-overlap100-kiwi-v2-title:{inference.fingerprint}"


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


ENGLISH_STOPWORDS = frozenset(
    "a an and are as at be by did do does for from how in is it its of on or that the "
    "this to was were what when which who why will with".split()
)


def any_term_query(terms: str) -> str:
    """OR the content words so an English or mixed question can match a document."""
    words = [word.lstrip("-") for word in terms.split() if word not in ENGLISH_STOPWORDS]
    return " or ".join(word for word in words if word and word != "or")


async def retrieve(
    dsn: str,
    inference: SearchInference,
    query: str,
    company_code: str | None = None,
    published_from: date | None = None,
    published_to: date | None = None,
    source_types: list[str] | None = None,
    instrument: str | None = None,
) -> list[Evidence]:
    if not query.strip() or len(query) > 2000:
        raise ValueError("Query must contain 1 to 2000 characters")
    if published_from and published_to and published_from > published_to:
        raise ValueError("Publication date range is reversed")
    if company_code:
        if instrument and instrument != f"KRX:{company_code}":
            raise ValueError("company_code and instrument disagree")
        instrument = f"KRX:{company_code}"
    embedding = vector_literal(await inference.embed_query(query))
    terms = await asyncio.to_thread(tokenize, query)
    latest = """
        WITH latest AS (
            SELECT DISTINCT ON (v.document_id) v.id AS version_id, x.id AS index_id
            FROM document_versions v JOIN document_indexes x ON x.version_id = v.id
            WHERE x.processing_version = %s ORDER BY v.document_id, v.current_seq DESC
        )
    """
    document_columns = """
        c.id::text AS chunk_id, v.id::text AS report_id, v.id::text AS document_version_id,
        v.title, v.publisher, v.published_at, c.page, c.locator, d.source_url, c.content,
        v.source_type, v.language,
        (SELECT i.symbol FROM document_instruments m JOIN instruments i ON i.id = m.instrument_id
            WHERE m.version_id = v.id AND i.market = 'KRX' ORDER BY i.symbol LIMIT 1)
            AS company_code,
        ARRAY(SELECT i.market || ':' || i.symbol FROM document_instruments m
            JOIN instruments i ON i.id = m.instrument_id WHERE m.version_id = v.id ORDER BY 1)
            AS instruments
    """
    document_source = """
        latest JOIN document_chunks c ON c.index_id = latest.index_id
        JOIN document_versions v ON v.id = latest.version_id
        JOIN documents d ON d.id = v.document_id
    """
    document_filters = """
        (%s::text[] IS NULL OR v.source_type = ANY(%s::text[]))
        AND (%s::date IS NULL OR v.published_at >= %s)
        AND (%s::date IS NULL OR v.published_at <= %s)
        AND (%s::text IS NULL OR EXISTS (SELECT 1 FROM document_instruments m
            JOIN instruments i ON i.id = m.instrument_id
            WHERE m.version_id = v.id AND i.market || ':' || i.symbol = %s))
    """
    document_parameters = (
        source_types or None,
        source_types or None,
        published_from,
        published_from,
        published_to,
        published_to,
        instrument,
        instrument,
    )
    async with await psycopg.AsyncConnection[DictRow].connect(
        dsn, row_factory=dict_row
    ) as connection:
        await connection.execute("SET LOCAL statement_timeout = '10s'")
        vector_rows = await (
            await connection.execute(
                f"""{latest} SELECT {document_columns}, c.embedding <=> %s::vector AS distance
                FROM {document_source} WHERE {document_filters}
                ORDER BY distance, c.id LIMIT 40""",
                (document_processing_version(inference), embedding, *document_parameters),
            )
        ).fetchall()
        any_terms = any_term_query(terms)
        document_keyword_rows = await (
            await connection.execute(
                f"""{latest} SELECT {document_columns} FROM {document_source}
                WHERE {document_filters}
                AND c.search_vector @@ websearch_to_tsquery('simple', %s)
                ORDER BY ts_rank_cd(c.search_vector, websearch_to_tsquery('simple', %s)) DESC,
                c.id LIMIT 40""",
                (
                    document_processing_version(inference),
                    *document_parameters,
                    any_terms,
                    any_terms,
                ),
            )
        ).fetchall()
    candidates = {
        row["chunk_id"]: Evidence.model_validate(row)
        for row in [*vector_rows, *document_keyword_rows]
    }
    fused = reciprocal_rank_fusion(
        [
            [row["chunk_id"] for row in vector_rows],
            [row["chunk_id"] for row in document_keyword_rows],
        ]
    )[:20]
    if not fused:
        return []
    ordered = [candidates[key] for key, _ in fused]
    rankings = await inference.rerank(
        query, [f"{item.title[:1000]}\n{item.content}" for item in ordered]
    )
    seen: set[int] = set()
    result = []
    for index, score in rankings:
        if index in seen or not 0 <= index < len(ordered) or not math.isfinite(score):
            raise ValueError("Reranker returned an invalid candidate ranking")
        seen.add(index)
        result.append(ordered[index].model_copy(update={"score": score}))
    return sorted(result, key=lambda item: -item.score)[:5]


FULL_WIDTH_ASCII = {code: code - 0xFEE0 for code in range(0xFF01, 0xFF5F)}


def bind_retriever(dsn: str, inference: SearchInference) -> Retriever:
    """The workflow's retriever: the message's filters applied to `retrieve`.

    The query has full-width ASCII folded to half-width and whitespace collapsed, so such
    variants share rerank cache entries; other characters (㈜, compatibility jamo) are kept.
    Nothing published after `as_of` is returned. A message without its own date filters gets
    the range of a relative expression in its question.
    """

    async def search(query: str, message: MessageInput, as_of: date) -> list[Evidence]:
        query = " ".join(query.translate(FULL_WIDTH_ASCII).split())
        published_from, published_to = message.published_from, message.published_to
        if not published_from and not published_to:
            session = await previous_session(dsn, as_of) if "어제" in message.question else None
            published_from, published_to = relative_range(message.question, as_of, session) or (
                None,
                None,
            )
        published_to = min(published_to or as_of, as_of)
        if published_from and published_from > published_to:
            return []
        return await retrieve(
            dsn,
            inference,
            query,
            message.company_code,
            published_from,
            published_to,
            list(message.source_types) if message.source_types else None,
            message.instrument,
        )

    return search
