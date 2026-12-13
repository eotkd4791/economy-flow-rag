"""The common document model and its immutable, content-addressed versions."""

import hashlib
import unicodedata
from datetime import date, datetime
from typing import Literal, Self
from urllib.parse import parse_qsl, urlsplit, urlunsplit
from uuid import uuid4

import psycopg
from psycopg.rows import DictRow, dict_row
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SourceType = Literal[
    "dart", "edgar", "ecos", "fred", "central_bank", "brokerage_pdf", "manual_html"
]
SECRET_PARAMETERS = {"crtfc_key", "api_key", "apikey", "token", "key"}


def normalize_url(url: str) -> str:
    """Canonical HTTPS URL without fragment; URLs carrying credentials are refused."""
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("Source URL must be HTTPS without credentials")
    if any(name.lower() in SECRET_PARAMETERS for name, _ in parse_qsl(parts.query)):
        raise ValueError("Source URL must not carry an API key")
    port = f":{parts.port}" if parts.port not in (None, 443) else ""
    return urlunsplit(("https", parts.hostname + port, parts.path or "/", parts.query, ""))


def normalize_body(text: str) -> str:
    return unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n").strip()


def sha256_hex(data: bytes | str) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()


class Instrument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    market: Literal["KRX", "US"]
    symbol: str
    name: str = ""

    @model_validator(mode="after")
    def valid_symbol(self) -> Self:
        digits = self.market == "KRX"
        allowed = "0123456789" if digits else "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-"
        length_ok = len(self.symbol) == 6 if digits else 1 <= len(self.symbol) <= 10
        if not length_ok or any(character not in allowed for character in self.symbol):
            raise ValueError(f"Invalid {self.market} symbol")
        return self

    @property
    def key(self) -> str:
        return f"{self.market}:{self.symbol}"


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")
    locator: str = Field(min_length=1)
    text: str = Field(min_length=1)
    page: int | None = Field(default=None, gt=0)

    @field_validator("text")
    @classmethod
    def normalized(cls, value: str) -> str:
        return normalize_body(value)


def body_of(sections: list[Section]) -> str:
    return "\n\n".join(section.text for section in sections)


class DocumentInput(BaseModel):
    """Every field is required; macro documents pass an explicit empty instrument list."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source_url: str
    source_type: SourceType
    provider: str = Field(min_length=1)
    language: Literal["ko", "en"]
    title: str = Field(min_length=1)
    publisher: str = Field(min_length=1)
    published_at: date
    collected_at: datetime
    content_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    raw_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    parser_version: str = Field(min_length=1)
    sections: list[Section] = Field(min_length=1)
    instruments: list[Instrument]

    @field_validator("source_url")
    @classmethod
    def canonical_url(cls, value: str) -> str:
        return normalize_url(value)

    @field_validator("collected_at")
    @classmethod
    def aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None:
            raise ValueError("collected_at must include a timezone")
        return value

    @model_validator(mode="after")
    def hash_matches_body(self) -> Self:
        if not self.body or self.content_sha256 != sha256_hex(self.body):
            raise ValueError("content_sha256 must be the hash of a nonempty body")
        return self

    @property
    def body(self) -> str:
        return body_of(self.sections)


async def save_document(dsn: str, document: DocumentInput) -> tuple[str, bool]:
    """Return (version_id, created); the same URL and body never creates a second version."""
    async with await psycopg.AsyncConnection[DictRow].connect(
        dsn, row_factory=dict_row
    ) as connection:
        await connection.execute(
            "INSERT INTO documents(id, source_url) VALUES (%s,%s) ON CONFLICT DO NOTHING",
            (uuid4(), document.source_url),
        )
        parent = await (
            await connection.execute(
                "SELECT id FROM documents WHERE source_url=%s FOR UPDATE", (document.source_url,)
            )
        ).fetchone()
        assert parent
        existing = await (
            await connection.execute(
                "SELECT id::text FROM document_versions WHERE document_id=%s AND content_sha256=%s",
                (parent["id"], document.content_sha256),
            )
        ).fetchone()
        version_id = existing["id"] if existing else str(uuid4())
        if existing:
            await connection.execute(
                "UPDATE document_versions SET current_seq="
                "nextval(pg_get_serial_sequence('document_versions', 'current_seq')) "
                "WHERE id=%s AND current_seq < "
                "(SELECT max(current_seq) FROM document_versions WHERE document_id=%s)",
                (version_id, parent["id"]),
            )
        else:
            await connection.execute(
                """INSERT INTO document_versions
                (id, document_id, version_no, source_type, provider, language, title, publisher,
                 published_at, collected_at, content_sha256, raw_sha256, parser_version, body)
                SELECT %s,%s,coalesce(max(version_no),0)+1,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s
                FROM document_versions WHERE document_id=%s""",
                (
                    version_id,
                    parent["id"],
                    document.source_type,
                    document.provider,
                    document.language,
                    document.title,
                    document.publisher,
                    document.published_at,
                    document.collected_at,
                    document.content_sha256,
                    document.raw_sha256,
                    document.parser_version,
                    document.body,
                    parent["id"],
                ),
            )
        for instrument in document.instruments:
            row = await (
                await connection.execute(
                    "INSERT INTO instruments(id, market, symbol, name) VALUES (%s,%s,%s,%s) "
                    "ON CONFLICT (market, symbol) DO UPDATE SET symbol=excluded.symbol "
                    "RETURNING id",
                    (uuid4(), instrument.market, instrument.symbol, instrument.name),
                )
            ).fetchone()
            assert row
            await connection.execute(
                "INSERT INTO document_instruments VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (version_id, row["id"]),
            )
    return version_id, not existing
