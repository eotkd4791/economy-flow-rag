from datetime import date
from typing import Literal

from economy import document

from economy_flow_rag.database import migrate
from economy_flow_rag.documents import Instrument, save_document
from economy_flow_rag.issues import disclosure_key, find_issues, link_issue

SAMSUNG = Instrument(market="KRX", symbol="005930")
HYNIX = Instrument(market="KRX", symbol="000660")


def test_only_disclosures_have_a_structured_key() -> None:
    filing = document(
        source_type="dart",
        provider="dart",
        source_url="https://dart.fss.or.kr/dsaf001/main.do?rcpNo=20260515000001",
    )
    assert disclosure_key(filing) == "dart:20260515000001"
    sec = document(
        source_type="edgar",
        provider="sec",
        source_url="https://www.sec.gov/Archives/edgar/data/320193/000032019326000010/a.htm",
    )
    assert disclosure_key(sec) == "sec:000032019326000010"
    assert disclosure_key(document()) is None


async def test_recollection_and_revisions_extend_one_issue(empty_schema: str) -> None:
    await migrate(empty_schema)
    first, _ = await save_document(empty_schema, document())
    revised, _ = await save_document(empty_schema, document("정정한 본문이다."))

    async def link(day: int, version: str, instruments: list[Instrument]) -> str:
        return await link_issue(
            empty_schema,
            issue_key="config:rate",
            title="금리 결정",
            origin="config",
            occurred_on=date(2026, 1, day),
            version_id=version,
            instruments=instruments,
        )

    created = await link(15, first, [SAMSUNG])
    again = await link(16, revised, [SAMSUNG, HYNIX])
    assert created == again
    for version in (first, revised):
        (issue,) = await find_issues(empty_schema, version_ids=[version])
        assert (issue.occurred_on, issue.title) == (date(2026, 1, 16), "금리 결정")
        assert issue.instruments == ["KRX:000660", "KRX:005930"]
    assert (await find_issues(empty_schema, issue_id=created))[0].title == "금리 결정"
    assert await find_issues(empty_schema, version_ids=[]) == []


async def test_corrected_config_applies_but_a_filing_keeps_its_date(empty_schema: str) -> None:
    await migrate(empty_schema)
    version, _ = await save_document(empty_schema, document())
    cases: tuple[tuple[Literal["config", "disclosure"], tuple[int, str]], ...] = (
        ("config", (16, "정정")),
        ("disclosure", (15, "원본")),
    )
    for origin, expected in cases:
        for day, title in ((15, "원본"), (16, "정정")):
            identifier = await link_issue(
                empty_schema,
                issue_key=f"{origin}:1",
                occurred_on=date(2026, 1, day),
                title=title,
                origin=origin,
                version_id=version,
                instruments=[SAMSUNG],
            )
        (issue,) = await find_issues(empty_schema, issue_id=identifier)
        assert (issue.occurred_on.day, issue.title) == expected
