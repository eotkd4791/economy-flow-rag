# 한·미 경제 흐름 RAG 명세

상태: 2026-12-11 구현 완료, offline 검증([결과](verification.md)). 이 문서는 확정된 D1–D13을 구현자에게 전달한다. 계획 커밋은 제품 완료를 뜻하지 않는다. 기존 구현 설명은 `design.md`, 이번 변경의 기술 설계는 `economy-design.md`, 결정은 ADR 0004·0005, 실행 순서는 `plan.md`, 증거 요구사항은 `test-plan.md`를 따른다.

## 목표와 범위

공시·중앙은행·정부 공공자료 중심의 한·미 경제 흐름 검색이다. 처음 만든 PDF 리포트 중심 검색은 ADR 0005로 제거했다. 본문은 원본 URL과 함께 로컬 PostgreSQL에 검색용으로 저장하며 외부 재배포하지 않는다. 공부용 프로젝트이며 검증 범위는 축소하지 않는다.

자동 출처는 DART, SEC EDGAR, ECOS(기준금리·소비자물가·원/달러 환율. 주택가격은 series 미정), FRED, 한국은행·Fed PDF/HTML이다. 한국 일별 시세(종목·KOSPI)는 금융위원회 공공데이터 API, 미국은 yfinance로 받는다. yfinance만 robots 예외이며 근거는 ADR 0004에 있다. pykrx·FinanceDataReader adapter는 남아 있지만 KRX 로그인 요구로 쓰지 않는다. 공급자 지원과 실제 접근 허가는 별개이며 정책 미확인 대상은 skip한다.

x.com, threads.net, threads.com, tossinvest.com, blog.naver.com, seekingalpha.com 및 해당 하위 도메인은 자동 등록·수집을 거부한다. 수동 입력은 사용자가 지정한 URL 한 건만 읽으며 링크 탐색, 로그인·유료벽·접근 차단 우회는 하지 않는다. 수동 모드에도 이용약관과 접근 제한을 적용한다.

월~금 07:00 Asia/Seoul에 launchd가 `economy-flow-rag collect` 한 번을 실행한다. ECOS/FRED/DART 키는 나중에 사용자가 제공한다. 테스트와 평가는 실제 Gemini를 절대 호출하지 않는다. 외부 API 실호출은 사용자가 별도로 실행하는 smoke에 한정한다. 웹 UI, 클라우드 배포, 자동 매매, 실시간 시세, OCR, 유료 fallback은 범위 밖이다.

## 보존할 계약

- 로컬 EmbeddingGemma 768차원·L2 정규화와 Qwen3 reranker, QMD 모델 파일 읽기 전용 재사용을 유지한다. PostgreSQL 키워드·정확 벡터 검색 → RRF 후보 20개 → rerank 최대 5개를 유지한다. 모델 fingerprint가 다른 index는 검색하지 않는다.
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

수익률은 이슈 날짜를 해당 거래소 현지 날짜로 해석하고, 그 날짜보다 엄격히 이전인 마지막 거래일 종가 C0를 기준으로 한다. 이후 시장 거래일 1·5·20번째 종가 Cn에 대해 100×(Cn/C0−1)을 계산한다. 이슈가 휴일이면 다음 거래일이 1일째다. 종목의 결측일을 건너뛰어 horizon을 바꾸지 않는다. KRX는 KOSPI, 미국은 S&P500을 같은 시작·종료 날짜로 비교하고 초과수익률은 종목 수익률−지수 수익률(%p)이다. 기본은 배당 미포함 비수정 종가(price return); 분할 등 corporate action 구간은 값 대신 unavailable을 반환한다. 0 분모·결측·미래 horizon은 사유와 null을 출력한다. 관련성은 인과성으로 표현하지 않는다.

## 검색·Q&A 계약

한·영 혼합 질문과 교차 언어 질문을 지원한다. "최신 버전"은 URL이 마지막으로 제공한 본문의 버전이다. 언어별 lexical 처리와 기존 multilingual embedding을 결합한다. source_types, instrument, published_from/to는 vector·keyword 후보 생성 전에 모두 적용한다. 기존 company_code는 KRX instrument 별칭이며 모순된 두 필터는 422다. 날짜는 문서 발행일 양끝 포함, 기본 검색은 URL별 최신 ready 버전이다.

기존 메시지 필드 외에 source_types(선택 목록), instrument(예: KRX:005930, US:AAPL), issue_id(선택 UUID)를 추가한다. 이슈 질문은 issue_id가 있거나 검색된 문서에 연결된 이슈가 있을 때 해당 종목의 저장 시세로 수익률을 계산한다. 모델이 계산한 숫자는 사용하지 않는다. API의 additive market_moves 목록과 서버가 붙인 답변 숫자 문단에 horizon·기준/종료일·종목·지수·수익률·초과수익률·출처·결측 사유를 함께 제공한다. 근거 없는 답변에는 등락을 사실처럼 붙이지 않는다. fake generator로 원문 citation과 손계산 숫자가 한 응답에 있는지 검증한다.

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

## 구현 규칙

Python의 기존 Pydantic·작은 Protocol·async 함수 패턴을 따른다. 새 추상 계층은 소비자에게 필요한 메서드만 노출한다. 테스트를 약화하거나 타입 검사 설정을 낮춰 완료하지 않는다. 구체 명령과 commit별 gate는 test-plan과 plan에 정의한다. 실제 API 키 smoke와 Gemini 실호출 평가는 이번 완료에 포함하지 않는다.
