from datetime import date
from pathlib import Path

import psycopg
import pytest
from economy import FakeModels
from pdf import make_pdf

from economy_flow_rag.database import migrate
from economy_flow_rag.document_ingestion import link_legacy_reports, publish_document
from economy_flow_rag.policy_transport import Fetched
from economy_flow_rag.sources import SourceError
from economy_flow_rag.sources.brokerage import collect_brokerage, load_manifest, parse_brokerage

ROOT = Path(__file__).parent
PDF = make_pdf(
    "Memory revenue outlook rises with demand for server DRAM and NAND products.",
    "Forecast operating profit is 10 trillion KRW, which is not a realized result.",
    pages=2,
)


async def fetch(url: str) -> Fetched:
    return Fetched(url, PDF, "application/pdf")


async def test_existing_hana_manifest_and_other_brokers_parse() -> None:
    hana = load_manifest(ROOT.parent / "data/reports.json")
    assert len(hana) == 3
    documents = await collect_brokerage(fetch, "hana", hana)
    assert [item.source_url for item in documents] == [item.source_url for item in hana]
    other = load_manifest(ROOT / "fixtures/economy/brokerage/other_broker.json")
    (result,) = await collect_brokerage(fetch, "synthetic", other)
    assert (result.publisher, result.published_at) == ("가상증권", date(2026, 2, 2))
    assert result.instruments[0].key == "KRX:000660"
    assert {item.page for item in result.sections} == {1, 2}


def test_non_pdf_and_scanned_content_is_rejected() -> None:
    report = load_manifest(ROOT / "fixtures/economy/brokerage/other_broker.json")[0]
    for payload in (b"<html>blocked</html>", make_pdf("x")):
        with pytest.raises(SourceError):
            parse_brokerage(payload, report, "synthetic")


async def test_bridge_links_only_reports_with_the_same_pdf_bytes(empty_schema: str) -> None:
    await migrate(empty_schema)
    report = load_manifest(ROOT / "fixtures/economy/brokerage/other_broker.json")[0]
    parsed = parse_brokerage(PDF, report, "synthetic")
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        for digest in (parsed.raw_sha256, "0" * 64):
            await connection.execute(
                "INSERT INTO reports (id, sha256, processing_version, title, company_code,"
                " publisher, published_at, source_url, status) VALUES (gen_random_uuid(), %s,"
                " 'v', 't', '000660', 'p', '2026-02-02', %s, 'ready')",
                (digest, report.source_url),
            )
    published = await publish_document(empty_schema, FakeModels(), parsed)
    for _ in range(2):
        await link_legacy_reports(empty_schema, published.version_id, parsed.raw_sha256)
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        cursor = await connection.execute(
            "SELECT r.sha256 FROM legacy_document_links l JOIN reports r ON r.id=l.report_id"
        )
        assert await cursor.fetchall() == [(parsed.raw_sha256,)]
