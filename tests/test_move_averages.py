from datetime import date, timedelta
from decimal import Decimal
from itertools import count

from economy_flow_rag.issue_returns import MarketMove, MoveAverage
from economy_flow_rag.market_context import MOVES_HEADING, average_moves, describe_moves

DAYS = count()
WARNING = "표본 2건뿐이라 일반화하기 어렵습니다"


def move(
    excess: str | None,
    horizon: int = 1,
    instrument: str = "KRX:000660",
    title: str = "FOMC",
    day: int | None = None,
) -> MarketMove:
    base = date(2026, 1, 1) + timedelta(days=next(DAYS) if day is None else day)
    value = Decimal(excess) if excess is not None else None
    return MarketMove(
        instrument=instrument,
        benchmark="INDEX:KOSPI",
        horizon=horizon,
        provider="fixture",
        base_date=base,
        end_date=base + timedelta(days=1),
        return_pct=value,
        benchmark_return_pct=Decimal(0) if value is not None else None,
        excess_pct_point=value,
        unavailable_reason=None if value is not None else "missing_price",
        issue_title=title,
        issue_date=date(2026, 1, 29),
    )


def test_two_issues_give_an_average_with_a_sample_warning() -> None:
    moves = [move("1.0285714285714285714285714286"), move("-0.50")]
    assert average_moves(moves) == [
        MoveAverage(
            instrument="KRX:000660",
            benchmark="INDEX:KOSPI",
            horizon=1,
            sample_size=2,
            average_excess_pct_point=Decimal("0.27"),
        )
    ]
    text = describe_moves(moves)
    assert text.startswith(MOVES_HEADING)
    assert text.splitlines()[-1].count("+0.27%p") == 1
    assert WARNING in text.splitlines()[-1]


def test_one_issue_has_no_average() -> None:
    assert average_moves([move("1.03")]) == []
    assert WARNING not in describe_moves([move("1.03")])


def test_unavailable_moves_are_excluded() -> None:
    assert average_moves([move("1.00"), move(None)]) == []
    (average,) = average_moves([move("1.00"), move(None), move("2.00")])
    assert average.sample_size == 2 and average.average_excess_pct_point == Decimal("1.50")


def test_horizons_and_instruments_are_averaged_separately() -> None:
    moves = [
        move("1.00", 1),
        move("3.00", 1),
        move("5.00", 5),
        move("7.00", 5, "KRX:005930"),
        move("9.00", 5, "KRX:005930"),
    ]
    assert {
        (a.instrument, a.horizon, a.sample_size, a.average_excess_pct_point)
        for a in average_moves(moves)
    } == {
        ("KRX:000660", 1, 2, Decimal("2.00")),
        ("KRX:005930", 5, 2, Decimal("8.00")),
    }


def test_the_average_rounds_half_up_on_the_printed_values() -> None:
    assert average_moves([move("1.03"), move("-0.50")])[0].average_excess_pct_point == Decimal(
        "0.27"
    )
    assert average_moves([move("-1.00"), move("0.01")])[0].average_excess_pct_point == Decimal(
        "-0.50"
    )


def test_issues_sharing_one_window_count_once() -> None:
    moves = [move("1.00", day=3, title="FOMC"), move("1.00", day=3, title="Powell")]
    assert average_moves(moves) == []
    (average,) = average_moves([*moves, move("2.00")])
    assert average.sample_size == 2 and average.average_excess_pct_point == Decimal("1.50")


def test_a_tiny_negative_average_prints_without_a_minus_sign() -> None:
    moves = [move("-0.01", day=1), move("0", day=2), move("0", day=3)]
    (average,) = average_moves(moves)
    assert str(average.average_excess_pct_point) == "0.00"
    assert "초과 +0.00%p" in describe_moves(moves).splitlines()[-1]
    assert "-0.00" not in describe_moves(moves)
