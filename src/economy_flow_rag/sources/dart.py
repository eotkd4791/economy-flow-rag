"""OpenDART: list.json search, then document.xml (a ZIP of SGML-like XML or HTML) per filing."""

import io
import json
import warnings
import zipfile
from datetime import date, datetime
from typing import Any
from urllib.parse import urlencode

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from bs4.element import NavigableString

from economy_flow_rag.collection_policy import PolicySkip
from economy_flow_rag.documents import DocumentInput, Instrument, Section
from economy_flow_rag.sources import (
    DOCUMENT_ERRORS,
    Fetch,
    SourceError,
    build_document,
    reject,
)

API = "https://opendart.fss.or.kr/api"
VIEWER = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="
MAX_ENTRIES = 20
MAX_UNZIPPED = 30 * 1024 * 1024


def parse_list(raw: bytes) -> tuple[list[dict[str, str]], int]:
    """Return the filings of one result page and the total page count."""
    payload: dict[str, Any] = json.loads(raw)
    status = payload.get("status")
    if status == "013":
        return [], 0
    if status == "020":
        raise PolicySkip("quota_exceeded")
    if status != "000":
        raise SourceError(f"DART returned status {status}")
    return payload["list"], int(payload["total_page"])


def parse_document(raw: bytes) -> list[Section]:
    """Real filings are not well-formed XML (unclosed tags, bare "&") and some are HTML.

    html.parser reads both and never expands DTD entities.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile:
        raise SourceError("DART document is not a ZIP archive") from None
    with archive:
        entries = archive.infolist()
        unsafe = any("/" in item.filename or "\\" in item.filename for item in entries)
        if unsafe or len(entries) > MAX_ENTRIES:
            raise SourceError("DART archive has unsafe entries")
        if sum(item.file_size for item in entries) > MAX_UNZIPPED:
            raise SourceError("DART archive is too large")
        documents = sorted(
            (item for item in entries if item.filename.lower().endswith(".xml")),
            key=lambda item: len(item.filename),
        )
        if not documents:
            raise SourceError("DART archive has no XML document")
        content = archive.read(documents[0])
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(content, "html.parser")
    for tag in soup(["head", "script", "style"]):
        tag.decompose()
    groups: list[tuple[str, list[str]]] = [("본문", [])]
    for node in soup.find_all(string=True):
        text = node.strip()
        if type(node) is not NavigableString or not text:
            continue
        if node.parent is not None and node.parent.name == "title":
            groups.append((text, [text]))
        else:
            groups[-1][1].append(text)
    return [
        Section(locator=f"section {number}: {title[:80]}", text="\n".join(lines))
        for number, (title, lines) in enumerate((item for item in groups if item[1]), 1)
    ]


def parse_filing(filing: dict[str, str], raw: bytes) -> DocumentInput:
    stock = filing.get("stock_code", "").strip()
    return build_document(
        sections=parse_document(raw),
        raw=raw,
        source_url=VIEWER + filing["rcept_no"],
        source_type="dart",
        provider="dart",
        language="ko",
        title=f"{filing['corp_name']} {filing['report_nm'].strip()}",
        publisher=filing["flr_nm"],
        published_at=datetime.strptime(filing["rcept_dt"], "%Y%m%d").date(),
        parser_version="dart-xml-1",
        instruments=[Instrument(market="KRX", symbol=stock, name=filing["corp_name"])]
        if stock
        else [],
    )


async def collect_dart(
    fetch: Fetch,
    key: str,
    corp_codes: list[str],
    since: date,
    until: date,
    rejected: list[str] | None = None,
) -> list[DocumentInput]:
    documents: list[DocumentInput] = []
    for corp_code in corp_codes:
        page, total = 1, 1
        while page <= total:
            query = urlencode(
                {
                    "crtfc_key": key,
                    "corp_code": corp_code,
                    "bgn_de": f"{since:%Y%m%d}",
                    "end_de": f"{until:%Y%m%d}",
                    "page_no": page,
                    "page_count": 100,
                }
            )
            filings, total = parse_list((await fetch(f"{API}/list.json?{query}")).content)
            for filing in filings:
                query = urlencode({"crtfc_key": key, "rcept_no": filing["rcept_no"]})
                raw = (await fetch(f"{API}/document.xml?{query}")).content
                try:
                    documents.append(parse_filing(filing, raw))
                except DOCUMENT_ERRORS as error:
                    reject(rejected, VIEWER + filing["rcept_no"], error)
            page += 1
    return documents
