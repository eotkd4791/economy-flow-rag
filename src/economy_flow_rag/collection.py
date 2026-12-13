"""Run every configured source once; one failure never stops the others."""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

import psycopg
from pydantic import BaseModel, ConfigDict, field_validator

from economy_flow_rag.collection_policy import PolicySkip, SourcePolicy
from economy_flow_rag.document_ingestion import link_legacy_reports, publish_document
from economy_flow_rag.documents import DocumentInput, Instrument, normalize_url
from economy_flow_rag.interfaces import DocumentEmbedder
from economy_flow_rag.issues import disclosure_key, link_issue
from economy_flow_rag.market_data import BENCHMARKS, save_bars, save_calendar, save_observations
from economy_flow_rag.market_providers import Download, fetch_data_go_kr, fetch_prices
from economy_flow_rag.policy_transport import USER_AGENT, PolicyTransport
from economy_flow_rag.settings import Settings
from economy_flow_rag.sources import Fetch, SeriesResult, macro_document
from economy_flow_rag.sources.brokerage import collect_brokerage, load_manifest
from economy_flow_rag.sources.central_bank import Bank, collect_central_bank
from economy_flow_rag.sources.dart import collect_dart
from economy_flow_rag.sources.ecos import EcosSeries, collect_ecos
from economy_flow_rag.sources.edgar import collect_edgar
from economy_flow_rag.sources.fred import collect_fred

logger = logging.getLogger(__name__)
LOCK_ID = 190832
REJECTED = "rejected_documents"
KST = ZoneInfo("Asia/Seoul")
OVERLAP = timedelta(days=7)
INITIAL_LOOKBACK = timedelta(days=30)
MACRO_LOOKBACK = timedelta(days=730)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DartConfig(Strict):
    policy: SourcePolicy
    corp_codes: list[str]


class EdgarConfig(Strict):
    policy: SourcePolicy
    companies: dict[str, int]


class EcosConfig(Strict):
    policy: SourcePolicy
    series: list[EcosSeries]


class FredConfig(Strict):
    policy: SourcePolicy
    series: list[str]


class BankConfig(Strict):
    policy: SourcePolicy
    bank: Bank


class BrokerConfig(Strict):
    provider: str
    policy: SourcePolicy
    manifest: str


class PriceConfig(Strict):
    provider: Literal["datagokr", "pykrx", "fdr", "yfinance"]
    policy: SourcePolicy
    upstream_url: str
    instruments: list[str]


class IssueConfig(Strict):
    issue_key: str
    occurred_on: date
    title: str
    source_url: str
    instruments: list[Instrument]

    @field_validator("source_url")
    @classmethod
    def canonical_url(cls, value: str) -> str:
        return normalize_url(value)


class CollectionConfig(Strict):
    dart: DartConfig
    edgar: EdgarConfig
    ecos: EcosConfig
    fred: FredConfig
    central_banks: list[BankConfig]
    brokers: list[BrokerConfig]
    prices: list[PriceConfig]
    issues: list[IssueConfig]

    @property
    def source_ids(self) -> list[str]:
        return [
            "dart",
            "edgar",
            "ecos",
            "fred",
            *(item.bank.provider for item in self.central_banks),
            *(item.provider for item in self.brokers),
            *(f"prices-{item.provider}" for item in self.prices),
        ]


@dataclass
class Outcome:
    source_id: str
    status: Literal["success", "failed", "skip"] = "success"
    reason: str | None = None
    created: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed: int = 0


class CollectionBusy(Exception):
    pass


Runner = Callable[[Outcome, date, date], Awaitable[None]]


class Collector:
    def __init__(
        self,
        settings: Settings,
        config: CollectionConfig,
        config_dir: Path,
        inference: DocumentEmbedder,
        transport: PolicyTransport,
        *,
        maximum: int | None = None,
        download: Download | None = None,
        today: Callable[[], date] = lambda: datetime.now(KST).date(),
    ):
        self.settings = settings
        self.dsn = settings.database_url
        self.config = config
        self.config_dir = config_dir
        self.inference = inference
        self.transport = transport
        self.maximum = maximum
        self.download = download
        self.today = today

    def _fetch(self, policy: SourcePolicy, *secrets: str, user_agent: str = USER_AGENT) -> Fetch:
        return lambda url: self.transport.fetch(url, policy, user_agent=user_agent, secrets=secrets)

    async def _publish(self, outcome: Outcome, documents: list[DocumentInput]) -> None:
        for document in documents[: self.maximum]:
            published = await publish_document(self.dsn, self.inference, document)
            outcome.created += published.created
            outcome.unchanged += not published.created
            if document.source_type == "brokerage_pdf":
                await link_legacy_reports(self.dsn, published.version_id, document.raw_sha256)
            key = disclosure_key(document)
            if key and document.instruments:
                await link_issue(
                    self.dsn,
                    issue_key=key,
                    occurred_on=document.published_at,
                    title=document.title,
                    origin="disclosure",
                    version_id=published.version_id,
                    instruments=document.instruments,
                )

    async def _publish_series(
        self, outcome: Outcome, results: list[SeriesResult], publisher: str, language: str
    ) -> None:
        for result in results:
            outcome.created += await save_observations(self.dsn, result.series, result.observations)
            outcome.skipped += result.skipped
            document = macro_document(result, publisher, language)
            if document:
                await self._publish(outcome, [document])
        if outcome.skipped:
            outcome.reason = "release_date_unverified"

    @staticmethod
    def _key(value: str) -> str:
        if not value:
            raise PolicySkip("missing_key")
        return value

    async def _dart(self, outcome: Outcome, since: date, until: date) -> None:
        config = self.config.dart
        key = self._key(self.settings.dart_api_key.get_secret_value())
        rejected: list[str] = []
        documents = await collect_dart(
            self._fetch(config.policy, key),
            key,
            config.corp_codes[: self.maximum],
            since,
            until,
            rejected,
        )
        await self._publish(outcome, documents)
        outcome.failed = len(rejected)

    async def _edgar(self, outcome: Outcome, since: date, until: date) -> None:
        config = self.config.edgar
        agent = self.settings.sec_user_agent
        if "@" not in agent:
            raise PolicySkip("missing_user_agent")
        rejected: list[str] = []
        documents = await collect_edgar(
            self._fetch(config.policy, user_agent=agent),
            dict(list(config.companies.items())[: self.maximum]),
            since,
            until,
            rejected,
        )
        await self._publish(outcome, documents)
        outcome.failed = len(rejected)

    async def _ecos(self, outcome: Outcome, since: date, until: date) -> None:
        config = self.config.ecos
        key = self._key(self.settings.ecos_api_key.get_secret_value())
        if not config.series:
            raise PolicySkip("nothing_configured")
        results = await collect_ecos(
            self._fetch(config.policy, key),
            key,
            config.series[: self.maximum],
            min(since, until - MACRO_LOOKBACK),
            until,
        )
        await self._publish_series(outcome, results, "한국은행", "ko")

    async def _fred(self, outcome: Outcome, since: date, until: date) -> None:
        config = self.config.fred
        key = self._key(self.settings.fred_api_key.get_secret_value())
        results = await collect_fred(
            self._fetch(config.policy, key),
            key,
            config.series[: self.maximum],
            min(since, until - MACRO_LOOKBACK),
            until,
        )
        await self._publish_series(outcome, results, "FRED", "en")

    def _bank(self, config: BankConfig) -> Runner:
        async def run(outcome: Outcome, since: date, until: date) -> None:
            rejected: list[str] = []
            documents, outcome.skipped = await collect_central_bank(
                self._fetch(config.policy), config.bank, since, until, rejected
            )
            await self._publish(outcome, documents)
            outcome.failed = len(rejected)

        return run

    def _broker(self, config: BrokerConfig) -> Runner:
        async def run(outcome: Outcome, since: date, until: date) -> None:
            reports = load_manifest(self.config_dir / config.manifest)
            rejected: list[str] = []
            documents = await collect_brokerage(
                self._fetch(config.policy), config.provider, reports[: self.maximum], rejected
            )
            await self._publish(outcome, documents)
            outcome.failed = len(rejected)

        return run

    def _prices(self, config: PriceConfig) -> Runner:
        async def run(outcome: Outcome, since: date, until: date) -> None:
            if not config.instruments:
                raise PolicySkip("nothing_configured")
            market = "US" if config.provider == "yfinance" else "KRX"
            keys = [BENCHMARKS[market], *config.instruments[: self.maximum]]
            for key in keys:
                if config.provider == "datagokr":
                    secret = self._key(self.settings.data_go_kr_api_key.get_secret_value())
                    fetch = self._fetch(config.policy, secret)
                    prices = await fetch_data_go_kr(fetch, secret, key, since, until)
                else:
                    await self.transport.authorize(config.upstream_url, config.policy)
                    prices = await asyncio.to_thread(
                        fetch_prices, config.provider, key, since, until, self.download
                    )
                created = await save_bars(self.dsn, prices.bars)
                outcome.created += created
                outcome.unchanged += len(prices.bars) - created
                outcome.skipped += len(prices.missing)
                if key == BENCHMARKS[market]:
                    if not prices.bars:
                        raise PolicySkip("no_new_data")
                    sessions = sorted([bar.session_date for bar in prices.bars] + prices.missing)
                    await save_calendar(
                        self.dsn, config.provider, market, since, max(sessions), sessions
                    )

        return run

    def runners(self) -> dict[str, Runner]:
        runners = [
            self._dart,
            self._edgar,
            self._ecos,
            self._fred,
            *(self._bank(item) for item in self.config.central_banks),
            *(self._broker(item) for item in self.config.brokers),
            *(self._prices(item) for item in self.config.prices),
        ]
        return dict(zip(self.config.source_ids, runners, strict=True))

    async def _link_configured_issues(self) -> None:
        for issue in self.config.issues:
            async with await psycopg.AsyncConnection.connect(self.dsn) as connection:
                cursor = await connection.execute(
                    "SELECT v.id::text FROM document_versions v JOIN documents d "
                    "ON d.id=v.document_id WHERE d.source_url=%s "
                    "ORDER BY v.current_seq DESC LIMIT 1",
                    (issue.source_url,),
                )
                found = await cursor.fetchone()
            if found:
                await link_issue(
                    self.dsn,
                    issue_key=issue.issue_key,
                    occurred_on=issue.occurred_on,
                    title=issue.title,
                    origin="config",
                    version_id=found[0],
                    instruments=issue.instruments,
                )

    async def run(
        self,
        *,
        since: date | None = None,
        until: date | None = None,
        only: str | None = None,
    ) -> list[Outcome]:
        """Explicit windows and limited smoke runs never move the cursors."""
        remember = since is None and until is None and self.maximum is None
        until = until or self.today()
        async with await psycopg.AsyncConnection.connect(self.dsn, autocommit=True) as db:
            locked = await (
                await db.execute("SELECT pg_try_advisory_lock(%s)", (LOCK_ID,))
            ).fetchone()
            if not locked or not locked[0]:
                raise CollectionBusy("Another collection run is active")
            run_id = uuid4()
            await db.execute(
                "INSERT INTO collection_runs(id, status) VALUES (%s,'running')", (run_id,)
            )
            outcomes: list[Outcome] = []
            status = "failed"
            try:
                for source_id, runner in self.runners().items():
                    if only and source_id != only:
                        continue
                    previous = await (
                        await db.execute(
                            "SELECT last_success_at FROM collection_cursors WHERE source_id=%s",
                            (source_id,),
                        )
                    ).fetchone()
                    start = since or (
                        previous[0].astimezone(KST).date() - OVERLAP
                        if previous
                        else until - INITIAL_LOOKBACK
                    )
                    outcome = await self._run_source(source_id, runner, start, until)
                    outcomes.append(outcome)
                    values = asdict(outcome)
                    await db.execute(
                        "INSERT INTO collection_source_results VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (run_id, *values.values()),
                    )
                    finished = outcome.status == "success" or outcome.reason == REJECTED
                    if remember and finished:
                        await db.execute(
                            "INSERT INTO collection_cursors(source_id, last_success_at) "
                            "VALUES (%s, %s) ON CONFLICT (source_id) "
                            "DO UPDATE SET last_success_at=excluded.last_success_at",
                            (source_id, datetime.combine(until, time(), KST)),
                        )
                await self._link_configured_issues()
                if not any(item.status == "failed" for item in outcomes):
                    status = "success"
            finally:
                await db.execute(
                    "UPDATE collection_runs SET status=%s, ended_at=now() WHERE id=%s",
                    (status, run_id),
                )
        return outcomes

    async def _run_source(
        self, source_id: str, runner: Runner, since: date, until: date
    ) -> Outcome:
        outcome = Outcome(source_id)
        try:
            await runner(outcome, since, until)
            if outcome.failed:
                outcome.status, outcome.reason = "failed", REJECTED
        except PolicySkip as skip:
            outcome.status, outcome.reason = "skip", skip.reason
        except Exception as error:
            logger.error("collection source=%s failed error=%s", source_id, type(error).__name__)
            outcome.status, outcome.reason = "failed", type(error).__name__
            outcome.failed += 1
        return outcome
