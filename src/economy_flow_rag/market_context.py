"""Server-computed price moves for the issues behind an answer; the model never writes them."""

import re
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from economy_flow_rag.domain import Evidence
from economy_flow_rag.interfaces import MarketContext
from economy_flow_rag.issue_returns import MarketMove, MoveAverage, load_moves
from economy_flow_rag.issues import find_issues
from economy_flow_rag.models import MessageInput
from economy_flow_rag.settings import Settings

MOVES_HEADING = "저장된 시세로 계산한 이슈 전후 등락 (인과관계를 뜻하지 않습니다):"
STOCKS = re.compile(
    r"주가|주식|증시|코스피|코스닥|나스닥|종목|시가총액|(\S+)주(?=[는가들의도를은]|\s|\?|$)"
)
NOT_STOCKS = {
    "지난",
    "이번",
    "다음",
    "저번",
    "요번",
    "매",
    "금",
    "전",
    "한",
    "두",
    "몇",
    "주",
    "제",
}
REACTION = re.compile(r"어땠|어떘|반응|등락|올랐|오른|떨어|내렸|상승|하락|움직|변했|수익률")
ADVICE = re.compile(
    r"사야|살까|사도|사는\s*게|매수|매입|팔아|팔까|팔지|파는\s*게|매도|투자할|투자해|담아|담을|"
    r"들어가|손절|익절|보유|추천|해야|\b(?:buy|sell|hold|should)\b",
    re.IGNORECASE,
)
TRADE_ADVICE = re.compile(
    r"(?:(?<![가-힣])|(?<=지금))사(?:야\s*(?:해|돼|되|하|할|겠)|도\s*(?:돼|될|되|괜찮)|\s*둘까|\s*두는\s*게|"
    r"는\s*(?:게|거)\s*(?:좋|나|맞|어때)|면\s*(?:돼|될|되(?!면)))|살까(?!지)|살\s*만\s*(?:해|하|한가)|"
    r"팔아야|팔까|팔아도|팔면\s*(?:돼|될|되(?!면))|파는\s*(?:게|거)\s*(?:좋|나|맞|어때)|"
    r"(?:매수|매도|매입|손절|익절|물타기|투자)\s*(?:할까|해야|해도|하는\s*게|하면\s*(?:돼|될))|"
    r"담을까|담아도|\bshould\s+(?:i|we)\s+(?:buy|sell)\b",
    re.IGNORECASE,
)
NOT_TRADE_ADVICE = re.compile(
    r"왜|이유|근거|영향|외국인|기관|정부|(?<![가-힣])한은(?!행)|한국은행|연준|증권사|"
    r"(?<![가-힣])기업(?!은행)|회장|특사|대통령|광복절"
)
TRADE_REFUSAL = "매수·매도 여부는 제가 결정할 수 없습니다."
INTENT = re.compile(r"까\s*(?:[?.!]|$)|돼\s*(?:[?.!]|$)|될지|만\s*해|기회|괜찮", re.MULTILINE)


def asks_trade_advice(question: str) -> bool:
    """Whether the question asks if the user should buy or sell, which is always refused.

    Only trading verbs in an asking form count (사야 해, 살까, 팔아야, 매수할까, 손절해야), so
    questions that merely mention trading (외국인 순매수 추이, 자기주식 매입 결정) still get
    an answer. A question about why or with what effect, or about what investors, institutions,
    governments, central banks, brokers or companies do, is about someone else's trade.
    """
    return bool(TRADE_ADVICE.search(question)) and not NOT_TRADE_ADVICE.search(question)


def asks_market_reaction(question: str) -> bool:
    """Whether the question asks how stock prices moved, the only kind the server answers itself.

    It must name stocks (주가, 주식, a sector such as 반도체주) and a past move (어땠, 올랐, ...).
    Advice words and the sentence endings of intent or forecast (~ㄹ까, ~돼, ~만해, 기회) keep
    the abstention, since word lists alone never cover every way to ask whether to buy. Asking
    by company or index name (하이닉스는, KOSPI는) is not recognized and also abstains.
    Over-matching is the model's to catch: `select_events` returns no events for such a question.
    """
    names_stocks = any(
        match.group(1) is None
        or not (
            match.group(1) in NOT_STOCKS
            or match.group(1).endswith("째")
            or match.group(1).isdigit()
        )
        for match in STOCKS.finditer(question)
    )
    return (
        names_stocks
        and bool(REACTION.search(question))
        and not ADVICE.search(question)
        and not INTENT.search(question)
    )


def model_text(answer: str) -> str:
    """The answer without the paragraph `describe_moves` appends to it."""
    return answer.partition("\n\n" + MOVES_HEADING)[0]


def stored_market_context(settings: Settings) -> MarketContext:
    async def context(
        message: MessageInput, cited: list[Evidence], as_of: date
    ) -> list[MarketMove]:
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
                    as_of - timedelta(days=1),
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
