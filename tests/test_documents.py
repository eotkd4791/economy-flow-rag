import asyncio

import psycopg
import pytest
from economy import document
from pydantic import ValidationError

from economy_flow_rag.database import migrate
from economy_flow_rag.documents import DocumentInput, Instrument, save_document

REQUIRED = [name for name, field in DocumentInput.model_fields.items() if field.is_required()]


@pytest.mark.parametrize("missing", REQUIRED)
def test_every_metadata_field_is_required(missing: str) -> None:
    values = document().model_dump()
    del values[missing]
    with pytest.raises(ValidationError):
        DocumentInput(**values)


@pytest.mark.parametrize(
    "changes",
    [
        {"language": "jp"},
        {"content_sha256": "0" * 64},
        {"title": "  "},
        {"source_url": "http://www.bok.or.kr/a"},
        {"source_url": "https://opendart.fss.or.kr/api/list.json?crtfc_key=secret"},
    ],
)
def test_invalid_metadata_is_rejected(changes: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        document(**changes)


def test_instrument_symbols_are_market_specific() -> None:
    assert Instrument(market="US", symbol="BRK.B").key == "US:BRK.B"
    for market, symbol in (("KRX", "AAPL"), ("US", "aapl"), ("KRX", "59300")):
        with pytest.raises(ValidationError):
            Instrument.model_validate({"market": market, "symbol": symbol})


async def test_same_body_is_one_version_and_changes_keep_history(empty_schema: str) -> None:
    await migrate(empty_schema)
    samsung = Instrument(market="KRX", symbol="005930")
    first = document(instruments=[samsung])
    results = await asyncio.gather(*(save_document(empty_schema, first) for _ in range(4)))
    assert len({version for version, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    revised, created = await save_document(empty_schema, document("기준금리를 인하했다."))
    assert created and revised != results[0][0]
    other, created = await save_document(
        empty_schema, document(source_url="https://www.bok.or.kr/other")
    )
    assert created and other != results[0][0]
    async with await psycopg.AsyncConnection.connect(empty_schema) as connection:
        rows = await (
            await connection.execute(
                "SELECT v.version_no, v.body FROM document_versions v JOIN documents d "
                "ON d.id=v.document_id WHERE d.source_url=%s ORDER BY 1",
                (first.source_url,),
            )
        ).fetchall()
    assert rows == [(1, "기준금리를 동결했다."), (2, "기준금리를 인하했다.")]
