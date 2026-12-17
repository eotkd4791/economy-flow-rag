"""Server-computed price moves for the issues behind an answer; the model never writes them."""

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from economy_flow_rag.domain import Evidence
from economy_flow_rag.interfaces import MarketContext
from economy_flow_rag.issue_returns import MarketMove, MoveAverage, load_moves
from economy_flow_rag.issues import find_issues
from economy_flow_rag.models import MessageInput
from economy_flow_rag.settings import Settings

MOVES_HEADING = "저장된 시세로 계산한 이슈 전후 등락 (인과관계를 뜻하지 않습니다):"
REACTION = re.compile(r"어땠|어떘|반응|주가|등락|올랐|오른|떨어|내렸|상승|하락|움직")
ADVICE = re.compile(r"사야|살까|사도|매수|팔아|팔까|팔지|매도|투자해")


def asks_market_reaction(question: str) -> bool:
    """Whether the question asks how prices moved, the only kind the server answers itself.

    A question that also asks whether to buy or sell is never one: that stays an abstention.
    """
    return bool(REACTION.search(question)) and not ADVICE.search(question)


def model_text(answer: str) -> str:
    """The answer without the paragraph `describe_moves` appends to it."""
    return answer.partition("\n\n" + MOVES_HEADING)[0]


def stored_market_context(settings: Settings) -> MarketContext:
    async def context(message: MessageInput, cited: list[Evidence]) -> list[MarketMove]:
        versions = [item.document_version_id for item in cited if item.document_version_id]
        issue_id = str(message.issue_id) if message.issue_id else None
        if not issue_id and not versions:
            return []
        wanted = message.instrument or (
            f"KRX:{message.company_code}" if message.company_code else None
        )
        providers = {"KRX": settings.market_provider_krx, "US": settings.market_provider_us}
        moves: list[MarketMove] = []
        for issue in await find_issues(
            settings.database_url, issue_id=issue_id, version_ids=versions
        ):
            for instrument in issue.instruments:
                if wanted and instrument != wanted:
                    continue
                for move in await load_moves(
                    settings.database_url,
                    issue.occurred_on,
                    instrument,
                    providers[instrument.split(":")[0]],
                ):
                    moves.append(
                        move.model_copy(
                            update={
                                "issue_id": issue.id,
                                "issue_title": issue.title,
                                "issue_date": issue.occurred_on,
                            }
                        )
                    )
        return moves

    return context


def _rounded(value: Decimal) -> Decimal:
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) + 0


def _percent(value: Decimal | None) -> str:
    assert value is not None
    return f"{_rounded(value):+}"


def average_warning(sample_size: int) -> str:
    return f"표본 {sample_size}건뿐이라 일반화하기 어렵습니다"


def average_moves(moves: list[MarketMove]) -> list[MoveAverage]:
    """Average the printed (two-decimal) excess returns, so a reader can redo the sum."""
    windows: dict[tuple[str, str, int, date | None, date | None], Decimal] = {}
    for move in moves:
        if move.excess_pct_point is not None:
            window = (
                move.instrument,
                move.benchmark,
                move.horizon,
                move.base_date,
                move.end_date,
            )
            windows.setdefault(window, _rounded(move.excess_pct_point))
    groups: dict[tuple[str, str, int], list[Decimal]] = {}
    for (instrument, benchmark, horizon, _, _), value in windows.items():
        groups.setdefault((instrument, benchmark, horizon), []).append(value)
    return [
        MoveAverage(
            instrument=instrument,
            benchmark=benchmark,
            horizon=horizon,
            sample_size=len(values),
            average_excess_pct_point=_rounded(sum(values, Decimal(0)) / len(values)),
        )
        for (instrument, benchmark, horizon), values in groups.items()
        if len(values) >= 2
    ]


def describe_moves(moves: list[MarketMove]) -> str:
    lines = [MOVES_HEADING]
    for move in moves:
        label = f"- {move.issue_title} ({move.issue_date}) {move.instrument} {move.horizon}거래일"
        if move.unavailable_reason:
            lines.append(f"{label}: 산출 불가({move.unavailable_reason})")
            continue
        lines.append(
            f"{label} {move.base_date}→{move.end_date}: {_percent(move.return_pct)}%, "
            f"{move.benchmark} {_percent(move.benchmark_return_pct)}%, "
            f"초과 {_percent(move.excess_pct_point)}%p (출처 {move.provider})"
        )
    for average in average_moves(moves):
        lines.append(
            f"- 평균 {average.instrument} {average.horizon}거래일 "
            f"초과 {_percent(average.average_excess_pct_point)}%p "
            f"({average.benchmark} 대비): {average_warning(average.sample_size)}"
        )
    return "\n".join(lines)
