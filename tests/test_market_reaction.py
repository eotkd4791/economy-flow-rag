import pytest

from economy_flow_rag.market_context import asks_market_reaction, asks_trade_advice


@pytest.mark.parametrize(
    "question",
    [
        "FOMC가 금리를 동결한 뒤 국내 반도체주는 보통 어땠어?",
        "1월 한은이 금리를 동결한 이유와 그 뒤 은행주는 어땠어?",
        "애플 10-Q 이후 주가는 어땠어?",
        "실적 발표 뒤 삼성전자 주가가 올랐어?",
        "CPI 발표 후 증시 반응은?",
        "애플 buyback 발표 뒤 주가는 어땠어?",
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
        "은행주 하락했는데 지금 들어갈까?",
        "반도체주 떨어졌는데 사둘까?",
        "주가 하락했는데 물타기 할까?",
        "주가 올랐는데 비중 늘릴까?",
        "반도체주 떨어졌는데 살 만해?",
        "주가 하락했는데 사면 돼?",
        "주가 올랐는데 갖고 있어도 돼?",
        "주식 하락했는데 지금이 기회야?",
        "반도체주 더 떨어질까?",
        "FOMC 뒤 주가 하락할까?",
        "저번주 환율은 어땠어?",
        "첫째주 환율은 어땠어?",
        "3주 동안 환율은 어땠어?",
        "주주들의 반응은 어땠어?",
        "제주는 어땠어?",
    ],
)
def test_other_questions_and_advice_are_not_reaction_questions(question: str) -> None:
    assert not asks_market_reaction(question)


@pytest.mark.parametrize(
    "question",
    [
        "그럼 지금 하이닉스 사야 해?",
        "삼성전자 지금 살까?",
        "반도체주 사도 될까?",
        "지금 팔아야 할까?",
        "애플 팔까 말까?",
        "주가가 떨어졌는데 손절해야 해?",
        "지금 매수해도 될까?",
        "엔비디아 매도할까?",
        "주가 하락했는데 물타기 할까?",
        "반도체주 담을까?",
        "하이닉스 사둘까?",
        "지금 사는 게 좋을까?",
        "Should I buy NVDA now?",
        "지금 사면 돼?",
        "지금 하이닉스 사면 될까?",
        "지금 팔면 될까?",
        "하이닉스 사는 거 어때?",
        "삼성전자 살 만해?",
        "Should we buy NVDA?",
        "기업은행 살까?",
        "신한은행 주식 살까?",
        "대기업 주식 사도 될까?",
        "Should I buy bonds before the Fed cuts?",
        "지금사야 해?",
        "삼성전자 지금사도 될까?",
    ],
)
def test_buy_or_sell_questions_are_trade_advice(question: str) -> None:
    assert asks_trade_advice(question)


@pytest.mark.parametrize(
    "question",
    [
        "외국인 순매수 추이 알려줘",
        "삼성전자 자기주식 매입 결정 내용은?",
        "삼성전자는 어떤 회사야?",
        "FOMC 이후 주가는 어땠어?",
        "이 공시를 어떻게 해석해야 해?",
        "보유 비중이 큰 종목은?",
        "기관 매도세가 이어진 이유는?",
        "Why did investors sell off chip stocks?",
        "미국 경기가 침체에 들어갈까?",
        "한은이 국채를 매입할까?",
        "외국인은 왜 삼성전자를 계속 매도할까?",
        "기관은 왜 반도체주를 팔까?",
        "정부가 반도체에 투자해야 하는 이유는?",
        "기업들이 AI에 투자하는 게 늘어난 이유는?",
        "자사주를 매입하는 게 주가에 어떤 영향을 줘?",
        "증권사들이 하이닉스를 매수해야 한다고 본 근거는?",
        "경기 침체에 들어가도 금리를 올려?",
        "예산안에 담아야 할 항목은?",
        "국민연금은 몇 살까지 받아?",
        "정년 연장되면 몇 살까지 일해?",
        "하이닉스는 어떤 회사야 하는 일이 뭐야?",
        "이재용 회장 사면 될까?",
        "이재용 사면되면 삼성전자 주가 오를까?",
        "광복절 특사로 사면 되나?",
    ],
)
def test_questions_about_trading_are_not_trade_advice(question: str) -> None:
    assert not asks_trade_advice(question)
