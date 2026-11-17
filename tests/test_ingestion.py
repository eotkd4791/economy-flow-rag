from datetime import date
from pathlib import Path
from typing import LiteralString, cast

import pytest

from stock_rag.ingestion import ReportSource, chunk_page, validate_source_url


def test_download_rejects_non_official_targets() -> None:
    for url in (
        "http://www.hanaw.com/a.pdf",
        "https://127.0.0.1/a.pdf",
        "https://www.hanaw.com.evil.test/a.pdf",
        "https://user:pass@www.hanaw.com/a.pdf",
        "https://www.hanaw.com:8443/a.pdf",
    ):
        with pytest.raises(ValueError):
            validate_source_url(url)


def test_page_chunks_preserve_table_header_and_never_cross_pages() -> None:
    text = "도표 1. 실적 전망 (단위: 조원)\n항목 2025F 2026F\n" + "매출액 300 400\n" * 100
    chunks = chunk_page(text)
    assert len(chunks) > 1
    assert all(len(chunk) <= 1800 for chunk in chunks)
    assert all("단위: 조원" in chunk and "2025F 2026F" in chunk for chunk in chunks)
    assert all("매출액 300 400" in chunk for chunk in chunks)


def test_manifest_prevents_path_escape() -> None:
    with pytest.raises(ValueError):
        ReportSource(
            title="회사 분석",
            company_code="005930",
            publisher="하나증권",
            published_at=date(2026, 1, 30),
            source_url="https://www.hanaw.com/a.pdf",
            filename="../outside.pdf",
        )


def make_pdf() -> bytes:
    import io

    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    stream = DecodedStreamObject()
    stream.set_data(
        b"BT /F1 12 Tf 40 750 Td "
        b"(Memory revenue outlook rises with demand for server DRAM and NAND. ) Tj "
        b"0 -20 Td (Forecast operating profit is 10 trillion KRW, not realized profit.) Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.asyncio
async def test_ingestion_publishes_atomically_and_filters_before_ranking(tmp_path) -> None:
    import hashlib
    import json
    import os
    from datetime import date
    from uuid import uuid4

    import psycopg
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from stock_rag.ingestion import ingest_manifest
    from stock_rag.retrieval import retrieve

    database_url = os.environ.get("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("TEST_DATABASE_URL is required for PostgreSQL integration")
    schema = "reports_test_" + uuid4().hex
    async with await psycopg.AsyncConnection.connect(database_url, autocommit=True) as db:
        await db.execute("CREATE EXTENSION IF NOT EXISTS vector")
        await db.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
    dsn = make_conninfo(database_url, options=f"-csearch_path={schema},public")
    pdf = make_pdf()
    source = {
        "title": "Memory company outlook",
        "company_code": "005930",
        "publisher": "Test",
        "published_at": "2026-01-30",
        "source_url": "https://www.hanaw.com/test.pdf",
        "filename": "report.pdf",
        "sha256": hashlib.sha256(pdf).hexdigest(),
    }
    pdf_dir = tmp_path / "pdfs"
    pdf_dir.mkdir()
    (pdf_dir / "report.pdf").write_bytes(pdf)
    manifest = tmp_path / "reports.json"
    manifest.write_text(json.dumps([source]))

    class Models:
        fingerprint = "test-model"
        fails = False
        calls = 0

        async def embed_documents(self, texts):
            self.calls += 1
            if self.fails:
                raise RuntimeError("embedding server unavailable")
            return [[1.0] + [0.0] * 767 for _ in texts]

        async def embed_query(self, text):
            return [1.0] + [0.0] * 767

        async def rerank(self, query, documents):
            return [(index, 1.0 - index * 0.01) for index in range(len(documents))]

    model = Models()
    try:
        async with await psycopg.AsyncConnection.connect(dsn) as db:
            migration: object = Path("migrations/001_reports.sql").read_text()
            await db.execute(cast(LiteralString, migration))
        model.fails = True
        with pytest.raises(RuntimeError, match="embedding server"):
            await ingest_manifest(dsn, model, manifest, pdf_dir)
        assert await retrieve(dsn, model, "Memory") == []
        model.fails = False
        created = await ingest_manifest(dsn, model, manifest, pdf_dir)
        assert created[0]["status"] == "created"
        calls = model.calls
        duplicate = await ingest_manifest(dsn, model, manifest, pdf_dir)
        assert duplicate[0]["status"] == "unchanged"
        assert duplicate[0]["report_id"] == created[0]["report_id"]
        assert model.calls == calls
        matches = await retrieve(dsn, model, "Memory revenue", company_code="005930")
        assert matches and matches[0].page == 1
        assert matches[0].source_url == source["source_url"]
        assert await retrieve(dsn, model, "Memory", company_code="000660") == []
        assert await retrieve(dsn, model, "Memory", published_to=date(2025, 12, 31)) == []
        model.fingerprint = "different-model"
        assert await retrieve(dsn, model, "Memory") == []
    finally:
        async with await psycopg.AsyncConnection.connect(database_url, autocommit=True) as db:
            await db.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.mark.asyncio
async def test_download_does_not_follow_redirect_outside_official_hosts(
    tmp_path, monkeypatch
) -> None:
    import httpx

    from stock_rag.ingestion import download_pdf

    requests: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(302, headers={"location": "https://attacker.test/stolen.pdf"})

    client_type = httpx.AsyncClient
    transport = httpx.MockTransport(respond)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client_type(transport=transport))
    source = ReportSource(
        title="회사 분석",
        company_code="005930",
        publisher="하나증권",
        published_at=date(2026, 1, 30),
        source_url="https://www.hanaw.com/allowed.pdf",
        filename="report.pdf",
    )
    with pytest.raises(ValueError, match="allowlisted"):
        await download_pdf(source, tmp_path)
    assert requests == ["https://www.hanaw.com/allowed.pdf"]
    assert not (tmp_path / "report.pdf").exists()


def test_revised_and_previous_tables_keep_their_own_headings() -> None:
    text = (
        "도표 1. 실적 추정 수정 후 (단위: 조원)\n항목 2025F 2026F\n"
        + "매출액 300 400\n" * 100
        + "도표 2. 실적 추정 수정 전 (단위: 조원)\n항목 2025F 2026F\n"
        + "매출액 200 300\n" * 100
    )
    chunks = chunk_page(text)
    revised = [chunk for chunk in chunks if "수정 후" in chunk]
    previous = [chunk for chunk in chunks if "수정 전" in chunk]
    assert revised and previous
    assert all("매출액 200 300" not in chunk for chunk in revised)
    assert all("매출액 300 400" not in chunk for chunk in previous)
