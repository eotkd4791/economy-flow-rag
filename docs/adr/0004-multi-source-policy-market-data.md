# ADR 0004: 정책을 확인한 다중 출처와 시세를 버전으로 연결한다

- 상태: 구현 계획으로 채택 (2026-12-11). D1–D13은 확정이며 실제 네트워크 활성화는 별도 smoke 범위다.
- 맥락: 기존 reports는 KRX 기업 하나·PDF 페이지·파일 해시를 전제로 한다. 경제 문서는 종목이 없거나 여러 개이며 HTML·시계열·수정 공시를 포함한다. 공개 문서나 무료 라이브러리라는 사실만으로 자동 수집·재이용을 허용할 수 없다.
- 결정: 기존 API/Protocol/ingestion-retrieval-inference 분리를 유지하고 문서 버전·index·종목 연결·시세/거시·이슈를 추가 테이블로 분리한다. 원본 URL+본문 해시는 문서 중복 기준, processing_version은 index 기준이다. 이전 migration과 대화 데이터를 바꾸지 않는다. D2–D9 상세 계약은 spec과 economy-design을 따른다.
- 정책 결정: 공통 transport에서 robots·도메인 간격·실제 연락처 User-Agent·terms allowlist를 집행한다. unknown은 skip, 명시적 차단은 reject다. robots 허용만으로 terms 승인으로 간주하지 않는다. 수동 URL도 접근 금지를 우회하지 않는다. 본문은 로컬 검색용으로만 보존하고 외부 배포하지 않는다.
- 시세 결정: FinanceDataReader/pykrx/yfinance를 별도 provider adapter로 지원한다. 명시적으로 선택한 provider의 비수정 일별 OHLCV를 사용하고 provider를 조용히 바꾸지 않는다. KOSPI/S&P500 price index와 같은 날짜의 가격수익률을 비교한다. corporate action·결측·미성숙 horizon은 null로 표시한다. 수익률은 코드로 계산하고 모델이 만든 숫자를 근거로 저장하지 않는다.
- 대안: 기존 reports 제약을 바로 완화하면 checkpoint·PDF 경로를 동시에 바꿔야 한다. 테이블을 추가하고 bridge하면 저장량은 늘지만 기존 API를 검증하며 점진 전환할 수 있다. 범용 crawler는 정책 검증 범위를 무제한으로 넓히므로 source registry와 단건 수동 입력을 택한다. 시세와 문서를 하나의 text chunk로만 저장하면 거래일·단위·수정치 계산을 재현하기 어려워 별도 정규 모델을 택한다. 자동 LLM 이슈 추출은 fixture 기반 결정적 검증과 맞지 않아 구조화 metadata·검토된 mapping을 사용한다.
- 결과: 공급자별 정책과 fixture 유지비가 추가된다. API 키나 정책 확인이 없으면 adapter는 구현되어도 live 데이터는 채워지지 않는다. 이는 완료 기준 축소가 아니며 offline 테스트 완료와 live 미검증을 분리해 보고한다. ADR 0001의 로컬 모델·Postgres와 ADR 0002의 HTTP 경계, ADR 0003의 Protocol·checkpoint 보존은 유지한다. ADR 0003의 당시 작업 범위였던 migration/코퍼스 변경 없음은 이번 확장에 한해 대체한다.

## 정책 실행 규칙

도메인 기본 최소 간격은 1초(프로젝트 보수적 설정)이며 공식 제한·robots Crawl-delay·설정값 중 가장 긴 간격을 적용한다. SEC 호스트들은 동일 limiter 그룹으로 묶는다. 재시도·pagination·redirect·robots 요청도 예산에 포함한다. 429 Retry-After를 지키고 최대 2회만 재시도하며 401/403·DART quota 오류는 우회하지 않는다. robots는 호스트별 run당 한 번 가져오며 최대 24시간 캐시, timeout/5xx/파싱 실패/401/403/429는 fail closed, 그 밖의 4xx는 RFC 9309에 따라 robots 규칙 없음으로 처리하되 terms 검토는 여전히 필수다. robots 요청의 redirect는 RFC 9309에 따라 같은 host 안에서 최대 5회 따라가고, 최종 응답을 같은 규칙으로 판정한다. 다른 host로 가거나 상한을 넘으면 fail closed다. 2026-12-13 DART가 `/robots.txt`를 `/error.html`(200 HTML)로 302 보내 robots_unavailable로 항상 skip되던 문제를 이 규칙으로 고쳤다. HTML 본문에는 robots 그룹이 없으므로 규칙 없음과 같다.

공식 HTTPS host만 자동 등록하며 redirect마다 host·경로·정책을 다시 검사한다. 수동 URL은 public IP만 허용하고 DNS 재해석·redirect 시 private/loopback/link-local·credential URL을 거부한다. 크기/시간/redirect 상한과 PDF magic 검사를 기존 경로에서 유지한다. DART ZIP은 경로 탈출·압축 해제 크기·entry 수를 제한하고 XML 외부 entity를 막는다.

## 공식 자료 확인 기록

2026-12-11 웹으로 확인했다. 아래는 기능·정책의 근거이며 실제 데이터 다운로드 smoke는 하지 않았다. 접근 실패는 허가가 아니며 `unverified`다. 정책 snapshot은 live 활성화 직전에 다시 확인한다.

| 대상 | 확인한 사실·구현 입력 | 미확인과 처리 |
| --- | --- | --- |
| [SEC API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) | 인증키 없는 submissions JSON, `https://data.sec.gov/submissions/CIK##########.json`; primaryDocument를 Archives 공시 본문으로 연결한다. | 실제 응답·CIK/ticker mapping은 fixture 후 수동 smoke. |
| [SEC fair access](https://www.sec.gov/about/webmaster-frequently-asked-questions) | 최대 10 requests/sec, 조직명·연락처가 있는 User-Agent 예시. 내부 기본 1 request/sec는 공식 상한보다 보수적이다. | 연락처 미설정은 skip. |
| [SEC robots](https://www.sec.gov/robots.txt) | robots 문서와 경로별 Disallow 존재 확인. | data.sec.gov robots는 도구 접근 실패(unverified), www 정책을 다른 host에 복사하지 않는다. |
| [DART 원문 가이드](https://opendart.fss.or.kr/guide/detail.do?apiGrpCd=DS001&apiId=2019003), [공시 검색 가이드](https://engopendart.fss.or.kr/guide/detail.do?apiGrpCd=DE001&apiId=AE00001) | 공시 API와 호출 제한 오류 020 확인. 구현 대상은 list.json 검색, document.xml 원문 ZIP/XML이다. | 한국어 list 상세 접근 실패, 정확한 무료 quota·endpoint payload는 unverified; 20,000/day 등을 확정값으로 쓰지 않는다. |
| [DART 약관](https://opendart.fss.or.kr/intro/terms.do) | 공식 약관 위치 확인. | 조항 전체·robots 읽기 실패, 재이용/저장 범위 검토 완료로 간주하지 않는다. |
| [ECOS Open API](https://ecos.bok.or.kr/api/) | 인증키 신청과 통계 Open API 제공 확인. | StatisticSearch/StatisticTableList/StatisticItemList의 정확한 path template·row limit·quota·이용약관·robots는 unverified. 금리/물가/환율/주택가격 series code는 검토된 catalog fixture에서 설정하고 추측하지 않는다. 2026-12-14에 약관·robots·series code를 확인했다(아래 live 활성화 기록). 주택가격은 아직 없다. |
| [FRED observations](https://fred.stlouisfed.org/docs/api/fred/series_observations.html) | `https://api.stlouisfed.org/fred/series/observations`와 api_key, observation/realtime 기간 제공. 단위·주기는 series metadata, 발표일은 release metadata와 연결한다. | realtime_start를 실제 발표일로 무조건 간주하지 않는다. series별 발표일 연결 검증이 필요하다. |
| [FRED 오류](https://fred.stlouisfed.org/docs/api/fred/errors.html), [약관](https://fred.stlouisfed.org/docs/api/terms_of_use.html) | 120 requests/min 초과 429 안내, API key 요구·한도 변경 가능·일부 series 제3자 권리·비보증 고지 요구 확인. README/CLI 도움말에 요구 고지를 넣는다. | robots는 fred host 접근 실패, api.stlouisfed.org도 별도 확인 필요. series별 권리는 자동 허용하지 않는다. |
| [Fed FOMC](https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm), [Disclaimer](https://www.federalreserve.gov/disclaimer.htm) | 공식 성명·의사록 HTML/PDF 링크 확인, 정확성·제3자 권리 무보증 안내 확인. | robots·정확한 수집 rate 상한 unverified. 개별 첨부물 권리 확인 필요. |
| [BOK](https://www.bok.or.kr/), [BOK robots](https://www.bok.or.kr/robots.txt) | 공식 한국은행 사이트를 registry 기준 host로 삼는다. | robots 접근 실패, 보고서 게시판 discovery URL·공공누리/저작권·rate limit은 unverified. 사이트 전체를 일괄 허용하지 않는다. |
| [FinanceDataReader](https://github.com/FinanceData/FinanceDataReader), [pykrx](https://github.com/sharebook-kr/pykrx) | 설치명 finance-datareader, pykrx와 시장 데이터 접근 라이브러리 존재 확인. | KRX/Naver 등 실제 upstream 정책·rate·Python 조합은 unverified. 라이브러리 라이선스가 데이터 사용권을 대신하지 않는다. |
| [yfinance](https://github.com/ranaroussi/yfinance) | 설치명 yfinance, 교육/연구 목적·개인 사용 안내, 자동 조정 기본값 안내 확인. auto_adjust=False를 명시한다. | Yahoo 약관·robots·안정된 quota·HTTP session 주입 가능 버전은 unverified. 내부 native transport도 정책 검증 대상. |
| 하나증권 및 다른 국내 증권사 | 기존 data/reports.json 원본 경로를 보존하고 provider별 registry로 일반화한다. | 현재 robots·이용약관·자동 discovery 허용 범위 unverified. 수동 manifest URL이라도 자동 run에서는 정책 검사한다. |

## live 활성화 기록 (2026-12-13)

약관 원문과 robots를 다시 확인하고 `data/sources.json`의 terms를 `allowed`로 바꾼 출처다. 나머지(BOK, 하나증권)는 `unverified`로 남긴다. ECOS는 2026-12-14에 확인해 `allowed`로 바꿨다(표 아래).

| 출처 | 근거 |
| --- | --- |
| SEC EDGAR | 공개 정보는 허가 없이 복사·배포 가능, 10 requests/sec, 연락처 User-Agent 필수([privacy](https://www.sec.gov/privacy), [accessing EDGAR data](https://www.sec.gov/os/accessing-edgar-data)). www robots는 `/Archives`를 막지 않고 data.sec.gov robots는 404다. |
| FRED | API key로 자동 접근 허용, 비보증 고지 필수([terms](https://fred.stlouisfed.org/docs/api/terms_of_use.html)). 설정한 CPIAUCSL·UNRATE·FEDFUNDS는 BLS·연준 자료로 제3자 저작권 표시가 없다. api.stlouisfed.org robots는 전체 허용, Crawl-delay 2초. |
| Fed | 연준 정보는 public domain, 출처 표기 요청([disclaimer](https://www.federalreserve.gov/disclaimer.htm)). robots 404. |
| DART | 개인·기업 누구나 이용 가능, 인증키 공유 금지, 이용량 제한 존재([terms](https://opendart.fss.or.kr/intro/terms.do)). 저장·재배포 조항은 없어 원문은 로컬 검색용으로만 쓴다. |
| ECOS (2026-12-14) | 「한국은행 경제통계 Open API 이용약관」(시행 2020-11-05, [ECOS API](https://ecos.bok.or.kr/api/)의 이용약관 팝업). 제5조 ①은 통계정보의 상업적 이용을 허용한다(상업적 이용을 제한한 통계는 작성기관 승인 필요). 제7조 ②는 "ECOS에서 제공된 정보임"의 표시를 요구한다. 저장·재배포 금지 조항은 없다. [robots.txt](https://ecos.bok.or.kr/robots.txt)는 `User-agent: *`에 빈 `Disallow:`라 `/api/`를 막지 않는다. 호출 한도 수치는 약관에 없고 "허용량 초과 시 인증키 사용 중단" 안내만 있다. 인증키는 양도할 수 없다(제6조 ② 5호). |

### ECOS series (2026-12-14)

`sample` 키와 실제 키로 StatisticSearch를 호출해 code를 확인했고 `data/sources.json`에 넣었다. 출처 표시는 README에 "한국은행 ECOS에서 제공된 정보"로 적는다. 소비자물가지수는 작성기관이 국가데이터처(구 통계청)이고 ECOS가 싣는 것이므로 약관 제5조 ①의 "상업적 이용을 제한하는 통계정보"가 아닌지 상업 이용 전에 다시 확인한다. 지금은 로컬 검색용이다.

| 지표 | STAT_CODE / ITEM_CODE1 | 주기·단위 | 발표일(`releases`) |
| --- | --- | --- | --- |
| 한국은행 기준금리 | 722Y001 / 0101000 | D, 연% | 금융통화위원회 통화정책방향 결정회의 16회(2025-01-16 ~ 2026-11-26, [한국은행](https://www.bok.or.kr/portal/singl/crncyPolicyDrcMtg/listYear.do?menuNo=200755&mtgSe=A&pYear=2025))의 회의일. 키는 `YYYYMMDD`이며 회의일과 같다. |
| 소비자물가지수 총지수 | 901Y009 / 0 | M, 2020=100 | 기준월 2025-01 ~ 2026-11은 국가데이터처 [2025년](https://kostat.go.kr/ansk/file/schedule_2025.pdf)·[2026년](https://kostat.go.kr/ansk/file/schedule_2026.pdf) 보도계획의 공표일. 키는 `YYYYMM`. |
| 원/달러 매매기준율 | 731Y001 / 0000001 | D, 원 | `"same_day"`: D일 값은 D일에 발표된 것으로 본다. |

- 기준금리는 결정 시리즈다. ECOS 일별 값은 역일 단위(710행)지만 회의일 외 날짜는 `releases`에 없어 저장하지 않으며, 목록의 마지막 키 이전의 미등재 행은 의도된 건너뜀이라 `release_date_unverified`로 세지 않는다. 마지막 키보다 뒤의 행만 미확인으로 센다. 회의일 16일 모두 ECOS 값이 결정 금리와 같다(2025-01-16 3.00, 2025-02-25 2.75, 2025-05-29 2.50, 2026-07-16 2.75, 2026-08-27 3.00, 2026-11-26 3.25 등). 회의 당일 오전에 결정이 발표된다.
- 매매기준율은 전 영업일(D-1) 오전 9시~오후 3시 30분 은행간 현물환 거래의 거래량 가중평균을 D일 아침에 고시한 값이다(2차 출처 [KB Think](https://kbthink.com/dictionary/view.html?dictId=KED-00001414)와 종가 기사 대조: ECOS 20250321=1459.2는 3/20 거래 평균, 20251218=1478.6). D일 장 시작 때 이미 알려진 값이라 `released_at = D`로 둔다. 1차 출처(서울외국환중개)와 ECOS DB의 실제 반영 시각은 확인하지 못했다.
- 소비자물가 2025-12월분은 2025-12-31에 공표됐다(같은 달 말일). 2026-12월분은 공표 예정(2026-12-31)이라 `releases`에 없다. 실제 공표일이 계획표와 다른 달이 있는지는 개별 보도자료로 대조하지 않았고, 2025-01·2025-02·2025-12·2026-11만 기사로 대조했다.
- 값이 바뀌는 경우: 이 코드는 `macro_observations`를 덮어쓰지 않는다. 고유 키는 `(series_id, period_start, period_end, vintage_key, content_sha256)`이고 `vintage_key`는 발표일이다([market_data.py](../../src/economy_flow_rag/market_data.py) `save_observations`, [005_market_data.sql](../../migrations/005_market_data.sql)). 같은 발표일에 값이 달라져 다시 받으면 `content_sha256`이 달라 새 행이 추가되고 옛 행은 남는다. 같은 값이면 `ON CONFLICT DO NOTHING`이다. 반면 `macro_series`의 `title`·`unit`·`frequency`는 `ON CONFLICT DO UPDATE`로 덮어쓴다.
- 소비자물가 기준연도 개편 위험: KDI 경제정보센터 검색 요약에 따르면 기준연도를 2025=100으로 개편한 결과가 2026-12-18에 공표되고 2025-01 ~ 2026-11 지수가 바뀔 수 있다(1차 출처 미확인). 사실이면 ECOS의 901Y009 값과 `UNIT_NAME`이 바뀐다. 위 동작에 따르면 개편값은 새 행으로 추가되지만 같은 `vintage_key`(원래 발표일) 아래 놓이고 `macro_series.unit`은 새 단위로 덮어써져 옛 `2020=100` 행도 새 단위로 읽힌다. 수집 때 값이 바뀐 것을 알아채는 장치가 없다. 개편 뒤에는 CPI 시리즈를 새 `series_key`로 분리하거나 단위와 `vintage_key`를 구분하는 변경이 필요하며, 지금은 구현하지 않았다.
- 문서 본문(`documents`)에는 최근 24개 기간의 값이 들어가므로 값이 바뀌면 본문 해시가 달라져 새 문서 버전이 생기고 이전 버전은 저장소에 보존된다. 검색은 문서마다 최신 버전만 읽으므로 옛 값은 검색되지 않는다. 문서 버전의 `published_at`은 기본적으로 본문 관측값의 `released_at` 최댓값이다. 다만 이미 저장된 기간이 발표일이 더 늦어지지 않은 채 다른 값으로 다시 들어오면(ECOS 개편값) 그 값은 수집일 전에는 알 수 없었으므로, 그 시리즈의 문서 버전은 수집일(KST) 이전으로 날짜를 매기지 않는다(`market_data.revision_day`). FRED 개정은 새 `realtime_start`를 발표일로 가져 이 규칙에 걸리지 않고 발표일 그대로 날짜가 매겨진다. 관측값 행의 `vintage_key`는 바꾸지 않는다. 수집 전에 이미 개편된 값은 옛 값이 저장돼 있지 않아 알아챌 수 없다.

시세는 provider를 시장별로 나눈다. 원본 시세는 로컬 DB에만 저장하고 Git·공개 화면에는 싣지 않으며, 공개 화면에는 서버가 계산한 등락률만 보인다.

| 시장 | provider | 근거 |
| --- | --- | --- |
| 한국 종목·KOSPI | `datagokr`: 금융위원회 주식시세정보(`GetStockSecuritiesInfoService_V2/getStockPriceInfo_V2`)와 지수시세정보(`GetMarketIndexInfoService_V2/getStockMarketIndex_V2`) | 공식 인증키 API이며 KRX 비수정 일별 시세와 등락률을 준다. 공공누리 제4유형(출처 표시, 비상업, 변경 금지)이라 출처를 README에 표시한다. 하루 늦게 갱신된다. `apis.data.go.kr/robots.txt`는 400이며 위 4xx 규칙으로 규칙 없음이다. |
| 미국 종목·S&P 500 | `yfinance` (`robots: "ignore"`) | 2026-12-13 사용자 결정으로 robots 예외를 둔다. Yahoo `query2.finance.yahoo.com/robots.txt`는 `Disallow: /`이고 약관은 개인 사용만 안내한다. 예외는 라이브러리 gate(`authorize`)에만 적용하고 transport의 일반 fetch는 계속 robots를 지킨다. 한 번 받은 구간은 다시 받지 않고 자동 실행은 마지막 성공일 이후만 받는다. |

pykrx와 FinanceDataReader는 쓰지 않는다. KRX 경로는 로그인(`KRX_ID`/`KRX_PW`)을 요구하고, pykrx 수정주가는 `Disallow: /`인 네이버 `fchart.stock.naver.com`을 부르며 KOSPI 지수를 받지 못한다. 2026-12-10 삼성전자 종가는 금융위 186,900원, pykrx(네이버) 186,700원으로 달랐다. 종목과 기준 지수는 같은 provider에서 읽어야 초과수익률을 계산하므로(`issue_returns.load_moves`), 한국은 종목·지수를 모두 금융위 API로 받는다.

## 남은 확인 사항

구현을 시작하기 위한 질문은 없다. API 키/SEC 연락처, ECOS 주택가격 series, BOK·증권사 discovery/terms, 시세 upstream 권리와 HTTP 주입 가능 버전은 live 활성화 전에 확인한다. 미확인 API 계약의 fixture는 `synthetic`이라고 표시하며 실서비스 호환 검증으로 보고하지 않는다. 자동 수집을 허용하려고 unknown을 true로 바꾸지 않는다.
