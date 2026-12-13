import io
import zipfile
from datetime import date
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from economy_flow_rag.collection_policy import PolicySkip
from economy_flow_rag.policy_transport import Fetched
from economy_flow_rag.sources import SourceError
from economy_flow_rag.sources.dart import collect_dart, parse_document, parse_list

FIXTURES = Path(__file__).parent / "fixtures/economy/dart"


def archive(name: str = "20260515000001.xml", content: bytes | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as target:
        target.writestr(name, content or (FIXTURES / "document.xml").read_bytes())
    return buffer.getvalue()


async def test_search_pages_and_filing_metadata() -> None:
    async def fetch(url: str) -> Fetched:
        query = parse_qs(urlsplit(url).query)
        if url.split("?")[0].endswith("list.json"):
            body = (FIXTURES / f"list_page{query['page_no'][0]}.json").read_bytes()
        else:
            body = archive()
        return Fetched(url, body, "")

    first, corrected = await collect_dart(
        fetch, "KEY", ["00126380"], date(2026, 5, 1), date(2026, 5, 31)
    )
    assert first.source_url == "https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260515000001"
    assert "KEY" not in first.source_url
    assert (first.published_at, first.instruments[0].key) == (date(2026, 5, 15), "KRX:005930")
    assert [item.locator for item in first.sections] == [
        "section 1: 1. 사업의 개요",
        "section 2: 2. 위험 요인",
    ]
    assert "위험이\n있다." in first.sections[1].text
    assert "기재정정" in corrected.title and corrected.source_url != first.source_url


def test_empty_result_quota_and_errors_are_not_documents() -> None:
    assert parse_list(b'{"status": "013"}') == ([], 0)
    with pytest.raises(PolicySkip, match="quota"):
        parse_list(b'{"status": "020"}')
    with pytest.raises(SourceError):
        parse_list(b'{"status": "010"}')


@pytest.mark.parametrize(
    "payload",
    [
        b"not a zip",
        archive("../escape.xml"),
        archive(content=b"<DOCUMENT><P>broken</DOCUMENT>"),
        archive(content=b'<!DOCTYPE d [<!ENTITY a "aaaa">]><DOCUMENT>&a;</DOCUMENT>'),
    ],
)
def test_unsafe_or_broken_archives_are_rejected(payload: bytes) -> None:
    with pytest.raises(SourceError):
        parse_document(payload)
