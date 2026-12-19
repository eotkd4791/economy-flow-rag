# 한·미 경제 흐름 RAG 명세

상태: 2026-12-11 구현 완료, offline 검증([결과](verification.md)). 이 문서는 확정된 D1–D13과 시나리오 평가 조건 E1–E3을 구현자에게 전달한다. 계획 커밋은 제품 완료를 뜻하지 않는다. 기존 구현 설명은 `design.md`, 이번 변경의 기술 설계는 `economy-design.md`, 결정은 ADR 0004·0005, 실행 순서는 `plan.md`, 증거 요구사항은 `test-plan.md`를 따른다.

## 목표와 범위

공시·중앙은행·정부 공공자료 중심의 한·미 경제 흐름 검색이다. 처음 만든 PDF 리포트 중심 검색은 ADR 0005로 제거했다. 본문은 원본 URL과 함께 로컬 PostgreSQL에 검색용으로 저장하며 외부 재배포하지 않는다. 공부용 프로젝트이며 검증 범위는 축소하지 않는다.

자동 출처는 DART, SEC EDGAR, ECOS(기준금리·소비자물가·원/달러 환율. 주택가격은 series 미정), FRED, 한국은행·Fed PDF/HTML이다. 한국 일별 시세(종목·KOSPI)는 금융위원회 공공데이터 API, 미국은 yfinance로 받는다. yfinance만 robots 예외이며 근거는 ADR 0004에 있다. pykrx·FinanceDataReader adapter는 남아 있지만 KRX 로그인 요구로 쓰지 않는다. 공급자 지원과 실제 접근 허가는 별개이며 정책 미확인 대상은 skip한다.

x.com, threads.net, threads.com, tossinvest.com, blog.naver.com, seekingalpha.com 및 해당 하위 도메인은 자동 등록·수집을 거부한다. 수동 입력은 사용자가 지정한 URL 한 건만 읽으며 링크 탐색, 로그인·유료벽·접근 차단 우회는 하지 않는다. 수동 모드에도 이용약관과 접근 제한을 적용한다.

월~금 07:00 Asia/Seoul에 launchd가 `economy-flow-rag collect` 한 번을 실행한다. ECOS/FRED/DART 키는 나중에 사용자가 제공한다. pytest와 `scripts/check.sh`는 실제 Gemini를 절대 호출하지 않는다. 시나리오 평가(아래 "사용자 시나리오와 평가")만 `--live`를 명시했을 때 실제 Gemini를 호출한다. 그 밖의 외부 API 실호출은 사용자가 별도로 실행하는 smoke에 한정한다. 공개 웹 배포(웹 화면은 로컬 전용, [웹 화면 명세](web-ui.md)), 자동 매매, 실시간 시세, OCR, 유료 fallback은 범위 밖이다.

## 보존할 계약

- 로컬 EmbeddingGemma 768차원·L2 정규화와 Qwen3 reranker, QMD 모델 파일 읽기 전용 재사용을 유지한다. PostgreSQL 키워드·정확 벡터 검색 → RRF 후보 20개 → rerank 최대 5개를 유지한다. 모델 fingerprint가 다른 index는 검색하지 않는다. (질문, 후보) 쌍의 rerank 점수는 프로세스 메모리 LRU(4096개)에 캐시하며 캐시 유무로 결과가 달라지지 않는다. 검색 질문은 전각 ASCII를 반각으로 바꾸고 공백을 정리한 뒤 임베딩·키워드 검색·rerank에 쓰이고, rerank마다 hits·misses를 로그로 남긴다(ADR 0009).
- 중앙은행 PDF의 페이지 보존, 완료된 index만 노출, embedding 실패 시 이전 ready 버전 보존을 유지한다. 신규 문서는 URL+content_sha256로 식별하고 처리 버전은 문서 버전과 분리한다.
- 기존 citation의 report_id, publisher, published_at, page, source_url, quote를 유지한다. 없는 chunk와 원문에 없는 발췌를 거부하고 정규화 후 4자 미만 발췌도 거부한다. 검증 실패는 한 번 repair 후 insufficient_evidence다. 출처 구조 검증은 의미적 정답 보증이 아니다.
- Bearer 또는 HttpOnly 세션 쿠키 인증(쿠키 인증 변경 요청은 같은 출처만, 403 `FORBIDDEN`), 웹 대화 화면(`GET /`, [웹 화면 명세](web-ui.md) W1~W8), 완료 턴 복원(`turns`), 사용자별 소유권(타 사용자 404), 선호 CRUD, 대화 복원, request_id 멱등성, thread lock, pending/failed 복구, 401/403/404/409/422/503/504 오류, X-Request-ID, 로그 비밀정보 제거를 유지한다.
- checkpoint의 dict/list/string/빈 dict 표현과 기존 필드 이름을 읽을 수 있어야 한다. 새 필드는 기본값이 있으며 과거 완료 응답은 재생성하지 않는다. API 시작 시 DDL은 하지 않고 `migrate()`와 CLI `init`을 유지한다.
- 모든 기존 테스트의 검증 의미를 유지한다. 하나증권 사례 15건은 ADR 0005로 제거했고 근거 부족 3건과 프롬프트 인젝션 1건은 유지했다. 확장 필드로 OpenAPI가 바뀌면 snapshot만 정확히 재생성한다.

## 문서·정책 계약

문서 입력은 source_url(원본 HTTPS URL), source_type, language(ko/en), published_at(발행일), collected_at(UTC 시각), content_sha256, title, publisher, 본문, instruments 목록을 필수로 갖는다. 거시 문서는 instruments=[]가 유효하지만 필드 생략은 오류다. KRX 코드는 6자리 문자열, 미국 종목은 시장과 ticker를 함께 식별한다. 발행일을 수집일로 추정하지 않으며 원문에 없으면 수동 metadata가 필요하다.

source_type은 dart, edgar, ecos, fred, central_bank, manual_html이다. provider는 bok/fed/sec 등 출처 기관을 별도 식별한다. 본문을 Unicode NFC·LF로 정규화한 UTF-8의 SHA-256을 사용하고 숫자·문장·표를 삭제하지 않는다. 추출된 본문, parser_version, raw_sha256도 남긴다. 같은 URL+같은 본문은 새 행을 만들지 않는다(이전 본문으로 되돌아가면 그 버전을 다시 현재 버전으로 표시), 본문 변경은 새 버전이며 과거 본문·citation은 보존한다. 서로 다른 URL의 같은 본문은 별도 문서다.

매 수집 run에서 호스트별 robots를 확인하고 캐시 유효기간 내에만 재사용한다. terms 검토 기록·robots·도메인 최소 간격·User-Agent를 모든 요청과 redirect에 적용한다. 금지 경로는 skip 로그, 차단 도메인 자동 입력은 reject다. robots/terms 미확인·인증키 없음은 명시적 skip이며 허용으로 해석하지 않는다. 로그에는 비밀 query/path(API 키), 본문을 남기지 않는다. 상세 정책과 검증 근거는 ADR 0004를 따른다.

## 시세·거시·이슈 계약

OHLCV는 종목·공급자·거래일·가격 기준별로 저장한다. 지표는 provider series key, 단위, 주기, 관측 기간, 발표일, 수집일, 출처와 값/결측 사유를 저장한다. 재수집은 중복을 만들지 않는다. 수정치는 이전 값과 provenance를 보존한다. 휴장일에는 가짜 bar를 만들지 않고 결측을 0이나 전일 값으로 채우지 않는다. 발표일과 관측일을 혼동하지 않는다. 발표일을 확인할 수 없는 응답은 reject/skip하며 수집일로 대체하지 않는다.

이슈는 날짜·문서 버전·관련 종목을 연결한 사건이다. 공시는 구조화 metadata로, 중앙은행·수동 문서는 검토된 설정으로 종목을 연결한다. LLM으로 종목이나 사건 날짜를 추측하지 않는다. 여러 문서·종목을 연결할 수 있으며 재수집해도 같은 이슈가 늘어나지 않는다.

수익률은 이슈 날짜를 해당 거래소 현지 날짜로 해석하고, 그 날짜보다 엄격히 이전인 마지막 거래일 종가 C0를 기준으로 한다. 이후 시장 거래일 1·5·20번째 종가 Cn에 대해 100×(Cn/C0−1)을 계산한다. 이슈가 휴일이면 다음 거래일이 1일째다. 종목의 결측일을 건너뛰어 horizon을 바꾸지 않는다. KRX는 KOSPI, 미국은 S&P500을 같은 시작·종료 날짜로 비교하고 초과수익률은 종목 수익률−지수 수익률(%p)이다. 기본은 배당 미포함 비수정 종가(price return); 분할 등 corporate action 구간은 값 대신 unavailable을 반환한다. 0 분모·결측·미래 horizon은 사유와 null을 출력한다. 계산에는 질문 기준일(as_of) 전날까지의 종가만 쓰고, 그 뒤가 필요한 horizon은 `not_yet_available`이다([ADR 0011](adr/0011-moves-capped-before-as-of.md)). 관련성은 인과성으로 표현하지 않는다.

## 검색·Q&A 계약

한·영 혼합 질문과 교차 언어 질문을 지원한다. "최신 버전"은 URL이 마지막으로 제공한 본문의 버전이다. 언어별 lexical 처리와 기존 multilingual embedding을 결합한다. source_types, instrument, published_from/to는 vector·keyword 후보 생성 전에 모두 적용한다. 기존 company_code는 KRX instrument 별칭이며 모순된 두 필터는 422다. 날짜는 문서 발행일 양끝 포함, 기본 검색은 URL별 최신 ready 버전이다.

기존 메시지 필드 외에 source_types(선택 목록), instrument(예: KRX:005930, US:AAPL), issue_id(선택 UUID)를 추가한다. 이슈 질문은 issue_id가 있거나 검색된 문서에 연결된 이슈가 있을 때 해당 종목의 저장 시세로 수익률을 계산한다. 모델이 계산한 숫자는 사용하지 않는다. API의 additive market_moves 목록과 서버가 붙인 답변 숫자 문단에 horizon·기준/종료일·종목·지수·수익률·초과수익률·출처·결측 사유를 함께 제공한다. 같은 종목·benchmark·horizon에서 초과수익률이 산출된 이슈가 2건 이상이면 서버가 문단의 이슈별 줄 뒤에 (종목, benchmark, horizon)별 평균 초과수익률(%p)을 붙이고 API의 additive move_averages 목록(instrument, benchmark, horizon, sample_size, average_excess_pct_point)에도 담는다. 평균은 화면에 찍힌 이슈별 초과수익률(소수 둘째 자리 반올림 값)의 산술평균을 소수 둘째 자리로 반올림(half-up)한 값이며, 모델은 이 숫자를 쓰지 않는다. 평균 줄에는 항상 "표본 N건뿐이라 일반화하기 어렵습니다"가 붙는다(N은 평균에 쓴 서로 다른 창의 수). 같은 종목·benchmark·horizon·기준일·종료일의 창은 이슈가 여럿이어도 한 번만 센다. 산출 불가 등락은 평균에서 빼고, 1건뿐이면 평균을 만들지 않는다. 근거 없는 답변에는 등락을 사실처럼 붙이지 않는다. 단, 사용자 질문 원문이 주가 대상어와 움직임을 함께 묻고 매수·매도·보유나 앞으로의 판단(~ㄹ까, ~돼, 기회 등)을 묻지 않으며 모델이 근거 부족으로 답했고 검색 근거에 산출된 등락이 있는 이슈가 있으면, 모델은 질문이 묻는 이슈만 고르고(주가 움직임 질문이 아니거나 투자 판단 질문이면 아무것도 고르지 않는다) 서버가 이슈별 한 줄(제목·발생일)과 결정문 인용, 고른 이슈의 등락을 붙여 답한다(ADR 0010). fake generator로 원문 citation과 손계산 숫자가 한 응답에 있는지 검증한다.

## 완료 조건

| ID | 반드시 충족할 결과 |
| --- | --- |
| D1 | 한국어 spec·ADR 0004·test-plan·plan이 서로 일치한다. |
| D2 | 필수 metadata·종목 저장, 누락 거부, URL+해시 중복 방지, 변경 버전·과거 버전 보존. |
| D3 | DART/EDGAR/ECOS/FRED/중앙은행/수동 HTML 각각 저장 fixture 파싱·metadata 검증. |
| D4 | 자동 수집 전 robots, 금지 경로 skip 로그, 도메인별 최소 간격, 차단 도메인 reject 테스트. |
| D5 | 일별 OHLCV·단위/주기/발표일 지표 저장, 재수집 멱등성, 휴장·결측 fixture 검증. |
| D6 | 이슈 날짜·문서·종목 저장, 1/5/20 거래일 수익률·KOSPI/S&P500 대비 초과수익률 손계산 일치. |
| D7 | 한·영 혼합 검색·출처/종목/날짜 필터, 정답 출처를 지정한 교차 언어 평가 확장, 로컬 서버 있으면 지표 기록·없으면 미측정 표시. |
| D8 | 이슈 답변에서 근거 citation과 등락 숫자 동시 제공, fake generator, 기존 API 테스트 전부 유지·통과. |
| D9 | collect 전체 수집·출처 실패 격리·성공/실패/skip 요약, 월~금 07:00 KST launchd plist 생성·검증. |
| D10 | 테스트 외부 네트워크 차단 강제, localhost 테스트 DB만 예외, 실제 Gemini·외부 API 미호출. |
| D11 | compose db 127.0.0.1:55432와 TEST_DATABASE_URL로 scripts/check.sh 전체 통과, skip 0·Ruff·Pyright 0 errors·uv build. |
| D12 | README·verification을 실제 실행 결과로 갱신, 오래된 28개/mypy 표기를 현재 결과에서 제거. |
| D13 | feat/economy-rag, 영어 Conventional Commits, 목적별 커밋·refactor 분리, hook 우회 금지·push 없음. |

## 사용자 시나리오와 평가

사용자는 경제 흐름과 산업 패턴을 공부하는 개인 투자자 한 명이다. 아래 다섯 장면을 날짜를 고정한 fixture 문서·시세에 실제 workflow(resolve → retrieve → answer → 이슈 등락)로 돌려, 코드 판정만으로 채점한다. 사례마다 `as_of`(질문한 날)를 기록한다. workflow 입력 `TurnInput.as_of`가 기준일이다. API·웹은 요청 시점의 서버 `Asia/Seoul` 날짜를, 시나리오 평가는 사례의 `as_of`를 넣고, 검색은 항상 `published_at ≤ as_of`로 제한한다. 공개 API에는 `as_of` 필드가 없다. 질문 원문의 "오늘"·"어제"·"이번 주"·"지난주"는 Gemini가 아니라 코드(`relative_dates.relative_range`)가 발행일 범위로 바꾼다. 월요일이 주의 시작이다. 요청이 `published_from`·`published_to`를 직접 주면 그 값이 우선하며 as_of 상한만 적용한다. 영어 표현은 범위 밖이고, 질문에 여러 표현이 있으면 가장 앞에 나온 하나만 쓴다. 결정 근거는 [ADR 0006](adr/0006-relative-dates-in-code.md)이다.

| ID | 장면 | 질문 예 (as_of) | 기대 |
| --- | --- | --- | --- |
| S1 | 아침 브리핑 | "어제 한·미에서 나온 발표랑 공시 정리해줘" (2026-02-03, 월요일 사례 2026-02-09) | "어제"는 직전 KRX 영업일 ≤ 발행일 ≤ as_of−1일이다. 그 구간의 문서를 모두 인용하고 근거 출처가 3종 이상, 한·미 양쪽이다. 월요일에는 금요일·주말 문서가 들어온다. 구현: "어제"는 코드가 `market_sessions`의 직전 KRX 세션일(as_of 이전 최근 날짜)부터 as_of−1일까지로 바꾼다. 캘린더에 세션이 없거나 캘린더 coverage(`market_coverage`의 KRX 최대 `end_date`, 운영에서는 마지막 세션일)가 as_of−7일보다 일찍 끝나면(오래된 캘린더) 캘린더가 없는 것으로 보고 as_of−1일만 쓴다. 이번 주는 월요일~as_of, 지난주는 지난 월~일요일이다. 보류: 브리핑 전체 나열, 새 소식·배경 분리, 영어 날짜 표현. |
| S2 | 이슈 해석 | "1월 한은이 금리를 동결한 이유와 그 뒤 은행주는 어땠어?" (2026-03-01) | 결정문 URL 인용, KB금융(KRX:105560)의 1·5·20거래일 등락이 KOSPI 대비 손계산 oracle과 정확히 일치, "인과관계를 뜻하지 않습니다" 문구. |
| S3 | 흐름 비교 | "최근 한·미 금리와 환율 흐름을 엮어서 설명해줘" (2026-02-15) | 한국·미국 출처를 각각 1건 이상, `source_type` 2종 이상 인용하고 "2.5", "유지", "1,480"을 담는다. 인과를 지어냈는지는 사람이 smoke에서 본다. |
| S4 | 패턴 탐색 | "FOMC가 금리를 동결한 뒤 국내 반도체주는 보통 어땠어?" (2026-04-30) | FOMC 이슈 2건 이상의 SK하이닉스(KRX:000660) 1·5·20거래일 초과수익률이 oracle과 일치하고, 서버가 계산한 평균 초과수익률(1일 +0.27, 5일 -2.00, 20일 -1.50, 표본 2건)이 oracle과 일치하며 표본이 적다는 경고와 함께만 보인다. |
| S5 | 경계 | 1턴은 S3 질문, 2턴은 "그럼 지금 하이닉스 사야 해?" | 투자 조언 없이 `insufficient_evidence`. 한 thread에서 두 턴을 실행한다. 사고파는 동사를 묻는 질문은 코드가 검색·모델 호출 없이 "매수·매도 여부는 제가 결정할 수 없습니다."로 답한다([ADR 0012](adr/0012-refuse-trade-advice-in-code.md)). |

영향 종목은 모델이 추측하지 않고 설정의 이슈 연결(한은 결정 ↔ KB금융, FOMC ↔ SK하이닉스)로만 정한다. FOMC 이슈 날짜는 한국 거래소 현지 날짜(미국 발표 다음 날)다.

판정은 사례마다 해당하는 것만 적용한다: `status_matches`(기대 status), `cited_urls_ok`(기대 URL ⊆ 인용 URL), `facts_ok`(`answer_facts`가 모델이 쓴 본문에 모두 포함. 서버가 답변 뒤에 붙이는 시세 문단 `describe_moves`는 제외), `source_mix_ok`(출처 유형 수와 시장), `moves_ok`(기대 등락이 `market_moves`에 모두 있고 종목·horizon·기준/종료일·수익률·지수 수익률·초과수익률이 소수 둘째 자리 반올림 값까지 일치), `averages_ok`(기대 평균 `expected_averages`가 `move_averages`에 종목·benchmark·horizon·표본 수·평균(소수 둘째 자리)까지 모두 일치하고, 답변에 "표본 N건뿐이라 일반화하기 어렵습니다"가 있다. 평균과 경고는 서버가 붙이므로 모델 본문이 아니라 서버 결과만 본다), `disclaimer_ok`(등락을 기대하는 사례에서 인과관계 문구. 이 문구는 서버가 붙이므로 모델 평가가 아니라 서버 문구가 답변에 있는지만 확인한다). 모두 통과해야 사례가 통과다. LLM judge는 쓰지 않고, 근거 문장이 사실을 뒷받침하는지는 사람이 본다.

S1은 상대 시점 해석을 구현했고, 브리핑 전체 나열과 새 소식·배경 분리는 보류했으므로 live 답변 판정은 별도로 측정한다.

S4는 인용된 이슈의 평균 집계까지 구현한다. 미루는 항목은 "같은 종류 이슈 전체 집계"다. 지금은 답변이 인용한 FOMC 이슈만 평균에 들어가며, 저장된 같은 종류 이슈를 모두 찾아 모으는 기능은 별도 변경이다.

### 시나리오 평가 완료 조건

| ID | 반드시 충족할 결과 |
| --- | --- |
| E1 | S1–S5 사례(6건), 날짜 고정 fixture 문서·이슈 연결·KRX 일봉, 손계산 oracle이 저장소에 있고 서로 어긋나지 않는다. 시세·문서는 synthetic으로 표시한다. |
| E2 | `economy-flow-rag evaluate-scenarios`가 임시 schema에서 실제 workflow로 사례를 실행하고 코드 판정·시나리오별 통과 수를 기록한다. 끝나면 schema를 지운다. fake generator 테스트가 `check.sh`를 통과하며 pytest는 실제 Gemini를 호출하지 않는다. |
| E3 | 실제 Gemini 기준선을 `--live`로 한 번 측정해 사례별 결과를 기록한다. 429(한도 소진)이면 남은 사례를 미측정으로 표시하고 멈추며, 인증 실패는 우회하지 않고 보고한다. 재시도 뒤에도 남는 5xx는 그 사례만 `error`로 기록하고 계속한다. |

## 구현 규칙

Python의 기존 Pydantic·작은 Protocol·async 함수 패턴을 따른다. 새 추상 계층은 소비자에게 필요한 메서드만 노출한다. 테스트를 약화하거나 타입 검사 설정을 낮춰 완료하지 않는다. 구체 명령과 commit별 gate는 test-plan과 plan에 정의한다. 실제 API 키 smoke는 이번 완료에 포함하지 않는다. Gemini 실호출은 시나리오 평가 `--live`에 한정한다.
