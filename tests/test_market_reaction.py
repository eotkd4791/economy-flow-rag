import pytest

from economy_flow_rag.market_context import asks_market_reaction


@pytest.mark.parametrize(
    "question",
    [
        "FOMC가 금리를 동결한 뒤 국내 반도체주는 보통 어땠어?",
        "1월 한은이 금리를 동결한 이유와 그 뒤 은행주는 어땠어?",
        "애플 10-Q 이후 주가는 어땠어?",
        "실적 발표 뒤 삼성전자 주가가 올랐어?",
        "CPI 발표 후 증시 반응은?",
    ],
)
def test_reaction_questions_name_stocks_and_a_move(question: str) -> None:
    assert asks_market_reaction(question)


@pytest.mark.parametrize(
    "question",
    [
        "애플 10-Q 발표 분위기는 어땠어?",
        "FOMC 9월 회의 반대 의견은 어땠어?",
        "한은 기준금리가 올랐어?",
        "1월 CPI 상승률은?",
        "지난주 환율은 어땠어?",
        "그럼 지금 하이닉스 사야 해?",
        "애플 주가 올랐는데 지금 투자할까?",
        "반도체주 떨어졌는데 담아도 될까?",
        "은행주 하락했는데 들어가도 돼?",
        "주가가 떨어졌는데 손절해야 해?",
        "The stock rose, should I buy?",
    ],
)
def test_other_questions_and_advice_are_not_reaction_questions(question: str) -> None:
    assert not asks_market_reaction(question)
