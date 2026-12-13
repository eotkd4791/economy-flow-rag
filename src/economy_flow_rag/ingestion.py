import asyncio
import hashlib
import json
import re
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TypedDict
from urllib.parse import urljoin, urlsplit
from uuid import uuid4

import httpx
import pdfplumber
import psycopg
from psycopg.rows import DictRow, dict_row
from pydantic import BaseModel, ConfigDict, Field, field_validator

from economy_flow_rag.interfaces import DocumentEmbedder
from economy_flow_rag.retrieval import processing_version, tokenize, vector_literal

MAX_PDF_BYTES = 20 * 1024 * 1024
ALLOWED_HOSTS = {"www.hanaw.com", "file.hanaw.com"}


class IngestResult(TypedDict):
    report_id: str
    title: str
    status: str
    chunks: int


def validate_source_url(url: str) -> str:
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or parts.hostname not in ALLOWED_HOSTS
        or parts.username is not None
        or parts.password is not None
        or parts.port not in (None, 443)
        or not parts.path.lower().endswith(".pdf")
    ):
        raise ValueError("Report URL must be an allowlisted official HTTPS PDF")
    return url


class ReportSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    company_code: str = Field(pattern=r"^[0-9]{6}$")
    publisher: str = Field(min_length=1, max_length=100)
    published_at: date
    source_url: str
    filename: str
    sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    first_page_body_left_ratio: float = Field(default=0, ge=0, le=0.5)

    @field_validator("source_url")
    @classmethod
    def official_url(cls, value: str) -> str:
        return validate_source_url(value)

    @field_validator("filename")
    @classmethod
    def local_filename(cls, value: str) -> str:
        if not re.fullmatch(r"[A-Za-z0-9_-]+\.pdf", value):
            raise ValueError("Filename must be a plain PDF basename")
        return value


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


def extract_pages(
    source: Path | BytesIO, first_page_body_left_ratio: float
) -> list[tuple[int, str]]:
    """Page texts in reading order; a cropped first page yields its main body, then sidebar."""
    result: list[tuple[int, str]] = []
    with pdfplumber.open(source) as pdf:
        if not 1 <= len(pdf.pages) <= 50:
            raise ValueError("PDF must contain 1 to 50 pages")
        for number, page in enumerate(pdf.pages, start=1):
            if number == 1 and first_page_body_left_ratio:
                left = page.width * first_page_body_left_ratio
                main = page.crop((left, 0, page.width, page.height))
                sidebar = page.crop((0, 0, left, page.height))
                texts = [main.extract_text() or "", sidebar.extract_text() or ""]
            else:
                texts = [page.extract_text() or ""]
            result.extend((number, text) for text in texts)
    if sum(len(text.strip()) for _, text in result) < 100:
        raise ValueError("PDF has no usable text; OCR is outside this project's scope")
    return result


def extract_chunks(path: Path, source: ReportSource) -> list[tuple[int, str]]:
    result = [
        (number, chunk)
        for number, text in extract_pages(path, source.first_page_body_left_ratio)
        for chunk in chunk_page(text)
    ]
    if len(result) > 500:
        raise ValueError("PDF exceeds 500 chunks")
    return result


async def download_pdf(source: ReportSource, directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / source.filename
    content = b""
    if destination.exists():
        if destination.is_symlink() or destination.stat().st_size > MAX_PDF_BYTES:
            raise ValueError("Invalid cached PDF")
        content = destination.read_bytes()
        if content.startswith(b"%PDF-") and source.sha256 == hashlib.sha256(content).hexdigest():
            return destination
    async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
        for attempt in range(3):
            try:
                url = source.source_url
                for _ in range(4):
                    validate_source_url(url)
                    async with client.stream("GET", url) as response:
                        if response.is_redirect:
                            url = urljoin(url, response.headers["location"])
                            continue
                        response.raise_for_status()
                        content_parts = []
                        size = 0
                        async for part in response.aiter_bytes():
                            size += len(part)
                            if size > MAX_PDF_BYTES:
                                raise ValueError("PDF exceeds 20 MiB")
                            content_parts.append(part)
                        content = b"".join(content_parts)
                        break
                else:
                    raise ValueError("Too many PDF redirects")
                break
            except (httpx.TransportError, httpx.HTTPStatusError) as error:
                transient = not isinstance(error, httpx.HTTPStatusError) or (
                    error.response.status_code in (408, 429) or error.response.status_code >= 500
                )
                if not transient or attempt == 2:
                    raise
                await asyncio.sleep(0.25 * (2**attempt))
    if not content.startswith(b"%PDF-"):
        raise ValueError("Downloaded document is not a PDF")
    digest = hashlib.sha256(content).hexdigest()
    if source.sha256 is not None and digest != source.sha256:
        raise ValueError("PDF hash differs from the reviewed manifest")
    with NamedTemporaryFile(dir=directory, suffix=".part", delete=False) as temporary:
        temporary.write(content)
        temporary_path = Path(temporary.name)
    temporary_path.replace(destination)
    return destination


def build_search_texts(title: str, chunks: list[tuple[int, str]]) -> list[str]:
    return [tokenize(title + " " + text) for _, text in chunks]


async def ingest_manifest(
    dsn: str,
    inference: DocumentEmbedder,
    manifest_path: Path,
    pdf_dir: Path,
) -> list[IngestResult]:
    raw = json.loads(manifest_path.read_text())
    if not isinstance(raw, list) or not 1 <= len(raw) <= 6:
        raise ValueError("Manifest must contain 1 to 6 reports")
    sources = [ReportSource.model_validate(item) for item in raw]
    results: list[IngestResult] = []
    for source in sources:
        path = await download_pdf(source, pdf_dir)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        version = processing_version(inference)
        async with await psycopg.AsyncConnection[DictRow].connect(
            dsn, row_factory=dict_row
        ) as connection:
            existing = await (
                await connection.execute(
                    "SELECT id::text FROM reports WHERE sha256 = %s AND processing_version = %s",
                    (digest, version),
                )
            ).fetchone()
        if existing:
            results.append(
                {
                    "report_id": existing["id"],
                    "title": source.title,
                    "status": "unchanged",
                    "chunks": 0,
                }
            )
            continue
        chunks = await asyncio.to_thread(extract_chunks, path, source)
        embeddings: list[str] = []
        for offset in range(0, len(chunks), 16):
            batch = [text for _, text in chunks[offset : offset + 16]]
            vectors = await inference.embed_documents(batch)
            if len(vectors) != len(batch):
                raise ValueError("Embedding result count differs from input count")
            embeddings.extend(vector_literal(vector) for vector in vectors)
        search_texts = await asyncio.to_thread(build_search_texts, source.title, chunks)
        report_id = str(uuid4())
        async with await psycopg.AsyncConnection[DictRow].connect(
            dsn, row_factory=dict_row
        ) as connection:
            inserted = await (
                await connection.execute(
                    """INSERT INTO reports
                (id, sha256, processing_version, title, company_code, publisher,
                 published_at, source_url, status)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'ready')
                ON CONFLICT (sha256, processing_version) DO NOTHING RETURNING id::text""",
                    (
                        report_id,
                        digest,
                        version,
                        source.title,
                        source.company_code,
                        source.publisher,
                        source.published_at,
                        source.source_url,
                    ),
                )
            ).fetchone()
            if inserted:
                async with connection.cursor() as cursor:
                    await cursor.executemany(
                        """INSERT INTO report_chunks
                        (id, report_id, page, ordinal, content, search_text, embedding)
                        VALUES (%s,%s,%s,%s,%s,%s,%s::vector)""",
                        [
                            (
                                str(uuid4()),
                                report_id,
                                page,
                                ordinal,
                                text,
                                search_texts[ordinal],
                                embeddings[ordinal],
                            )
                            for ordinal, (page, text) in enumerate(chunks)
                        ],
                    )
            else:
                existing = await (
                    await connection.execute(
                        "SELECT id::text FROM reports "
                        "WHERE sha256 = %s AND processing_version = %s",
                        (digest, version),
                    )
                ).fetchone()
                if existing is None:
                    raise RuntimeError("Concurrent ingestion did not publish a report")
                report_id = existing["id"]
        results.append(
            {
                "report_id": report_id,
                "title": source.title,
                "status": "created" if inserted else "unchanged",
                "chunks": len(chunks) if inserted else 0,
            }
        )
    return results
