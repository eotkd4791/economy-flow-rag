# 경제 RAG 구현 커밋 계획

> 경제 흐름 RAG 전환·이름 변경(economy-flow-rag) 전의 기록이다. 본문의 `stock_rag`·`stock-rag` 경로와 명령은 당시 이름이다.

상태: 01–28 구현 완료(2026-12-11). 계획에 없던 커밋은 `docs(plan): keep live evaluation and gate price libraries on review`(23 다음)와 `fix(collection): keep late macro releases, splits and exact dates`(27 다음)다. 28 다음에는 독립 리뷰 지적 11건의 `fix(...)` 커밋 10개와 문서 커밋을 추가했다. 계획 산출물 커밋은 `docs(plan): define economy RAG spec, ADR and commit plan`이다. 이 파일 자체가 작업 checklist이며 별도 tasks/ 목록은 만들지 않는다. 브랜치는 `feat/economy-rag`, push 없음. 기존 HEAD는 `7795598`이며 작업 시작 시 clean 상태를 확인했다.

## 순서와 gate

spec → ADR 0004/economy-design → test-plan에서 다음 예상 커밋을 도출했다. 번호 순서대로 진행한다. 각각 바로 앞 단계까지 의존하며 독립 adapter라도 이번에는 순차 구현한다. refactor는 02에만 분리했고 의존성 추가도 별도 build commit이다. 모든 커밋은 focused test와 `TEST_DATABASE_URL=postgresql://stock_rag:local-rag-password@127.0.0.1:55432/stock_rag scripts/check.sh`를 통과해야 한다. 실패 상태를 다음 커밋에 넘기지 않는다. 시작 전 기존 suite 기준선을 기록하고 실패가 있으면 원인을 먼저 해결한다.

기본 focused 명령은 `uv run pytest -q <아래 테스트 파일>`이다. fixtures 디렉터리에는 저장된 payload와 expected/provenance를 포함한다. 전체 gate에는 real DB가 필요하고 네트워크 guard는 첫 commit부터 유지한다. 커밋 전에 git diff --check와 변경 범위를 확인한다. 신규 구현 동작 테스트는 실제 실패를 관찰한 뒤 최소 구현으로 통과시킨다. 단순 dependency/doc commit에는 불필요한 제품 테스트를 만들지 않는다.

API 경계 commit 20·22·23은 파일 수가 많지만 계약·직렬화·OpenAPI를 함께 갱신해야 매 commit이 green이다. 내부 작업은 입력 타입→serializer→소비자→integration test 순서로 진행한다. 관련 없는 refactor는 섞지 않는다.

## 01. test(safety): block external network access during tests

- [x] 목적/수용 조건: 테스트 전역 송신 차단·실제 DB 필수·skip 0 gate를 먼저 구축한다.
- 파일: `tests/conftest.py`, `tests/test_network_guard.py`, `scripts/check.sh`
- 추가 검증: 외부/localhost 포트·native send 차단, MockTransport/ASGI/DB 허용. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D10 D11.

## 02. refactor(tests): reuse migrations in ingestion fixtures

- [x] 목적/수용 조건: 001 SQL 직접 실행을 migrate()로 교체하고 기존 assertion을 보존한다.
- 파일: `tests/test_ingestion.py`, `tests/test_migrations.py`
- 추가 검증: 001–003 재실행·기존 fixture 동등성. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D11 D13.

## 03. feat(documents): persist immutable source versions

- [x] 목적/수용 조건: 004 schema와 필수 metadata·동시 중복 방지 저장을 추가한다.
- 파일: `migrations/004_documents.sql`, `src/stock_rag/documents.py`, `tests/test_documents.py`, `tests/test_migrations.py`
- 추가 검증: D2 누락·URL/hash·revision·upgrade. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D2 D11.

## 04. feat(ingestion): publish versioned document indexes

- [x] 목적/수용 조건: DocumentEmbedder를 재사용해 본문 저장과 ready index 발행을 분리한다.
- 파일: `src/stock_rag/document_ingestion.py`, `src/stock_rag/interfaces.py`, `tests/test_document_ingestion.py`
- 추가 검증: atomic ready·fingerprint·embedding 실패·과거 버전. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D2 D7.

## 05. feat(policy): enforce source access rules

- [x] 목적/수용 조건: registry allowlist·robots·rate·redirect·terms 정책 경계를 만든다.
- 파일: `src/stock_rag/collection_policy.py`, `src/stock_rag/policy_transport.py`, `tests/test_collection_policy.py`, `tests/test_policy_transport.py`, `tests/fixtures/economy/policy/`
- 추가 검증: fake clock·robots·429·redirect·비밀 로그·blocked domain. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D4.

**Checkpoint:** 앞 단계의 수용 조건·전체 gate 결과와 spec/ADR 일치를 확인하고 다음 단계로 진행한다. 실제 live 미검증을 fixture 통과로 대체 보고하지 않는다.

## 06. build(deps): add HTML and XML parser dependencies

- [x] 목적/수용 조건: beautifulsoup4/defusedxml을 실제 resolve·lock한다.
- 파일: `pyproject.toml`, `uv.lock`
- 추가 검증: uv sync --frozen, import·기존 전체 gate. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D3 D11.

## 07. feat(sources): parse manual HTML links

- [x] 목적/수용 조건: 단건 수동 HTML을 정책 transport→공통 문서로 연결한다.
- 파일: `src/stock_rag/sources/manual.py`, `src/stock_rag/sources/__init__.py`, `tests/test_sources_manual.py`, `tests/fixtures/economy/manual/`
- 추가 검증: 한 URL·날짜 필수·위치·SSRF·접근 금지. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D2 D3 D4.

## 08. feat(sources): ingest DART disclosure documents

- [x] 목적/수용 조건: 검색 pagination과 ZIP/XML 파싱·종목 metadata를 연결한다.
- 파일: `src/stock_rag/sources/dart.py`, `tests/test_sources_dart.py`, `tests/fixtures/economy/dart/`
- 추가 검증: 검색·정정·020·ZIP/XML 보호. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D3 D4.

## 09. feat(sources): ingest EDGAR filings

- [x] 목적/수용 조건: SEC submissions→본문·CIK/ticker·User-Agent 계약을 연결한다.
- 파일: `src/stock_rag/sources/edgar.py`, `tests/test_sources_edgar.py`, `tests/fixtures/economy/edgar/`
- 추가 검증: recent/past pagination·본문·UA 누락·429. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D3 D4.

## 10. feat(sources): ingest central bank publications

- [x] 목적/수용 조건: BOK/Fed 각각 HTML/PDF discovery와 metadata를 제공한다.
- 파일: `src/stock_rag/sources/central_bank.py`, `tests/test_sources_central_bank.py`, `tests/fixtures/economy/central_bank/`
- 추가 검증: 양 기관·양 형식·발행일·정책 skip. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D3 D4.

## 11. feat(sources): generalize brokerage PDF collection

- [x] 목적/수용 조건: 기존 하나 경로 유지·다른 증권사 registry·legacy bridge를 추가한다.
- 파일: `src/stock_rag/sources/brokerage.py`, `src/stock_rag/document_ingestion.py`, `tests/test_sources_brokerage.py`, `tests/fixtures/economy/brokerage/`
- 추가 검증: 기존 PDF/crop·ID·중복 bridge·원문 없으면 skip. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D2 D3.

**Checkpoint:** 앞 단계의 수용 조건·전체 gate 결과와 spec/ADR 일치를 확인하고 다음 단계로 진행한다. 실제 live 미검증을 fixture 통과로 대체 보고하지 않는다.

## 12. feat(market): persist daily bars and macro observations

- [x] 목적/수용 조건: 005와 시세·series/vintage 저장 계약을 구현한다.
- 파일: `migrations/005_market_data.sql`, `src/stock_rag/market_data.py`, `tests/test_market_data.py`, `tests/test_macro_data.py`, `tests/test_migrations.py`
- 추가 검증: OHLC constraints·revision·휴장·단위/발표일. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D5 D11.

## 13. feat(sources): ingest ECOS statistical series

- [x] 목적/수용 조건: 네 경제 영역 catalog·관측·release metadata를 연결한다.
- 파일: `src/stock_rag/sources/ecos.py`, `tests/test_sources_ecos.py`, `tests/fixtures/economy/ecos/`
- 추가 검증: 네 영역·발표일 미확인 거부·오류·중복. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D3 D5.

## 14. feat(sources): ingest FRED series and releases

- [x] 목적/수용 조건: series/observations/release/vintage와 문서화를 연결한다.
- 파일: `src/stock_rag/sources/fred.py`, `tests/test_sources_fred.py`, `tests/fixtures/economy/fred/`
- 추가 검증: 단위·주기·결측·수정·발표일·429. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D3 D5.

## 15. build(deps): add daily market data providers

- [x] 목적/수용 조건: finance-datareader/pykrx/yfinance/pandas를 검증한 범위로 lock한다.
- 파일: `pyproject.toml`, `uv.lock`
- 추가 검증: Python 3.12 resolve·native HTTP guard·전체 gate. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D5 D10 D11.

## 16. feat(market): normalize Korean daily prices

- [x] 목적/수용 조건: FDR와 pykrx adapter·KOSPI·거래일 coverage를 구현한다.
- 파일: `src/stock_rag/market_providers.py`, `tests/test_market_providers.py`, `tests/fixtures/economy/market_kr/`
- 추가 검증: 두 provider·휴장·결측·split·session 정책 주입. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D4 D5.

## 17. feat(market): normalize US daily prices

- [x] 목적/수용 조건: yfinance와 S&P500·raw OHLCV를 구현한다.
- 파일: `src/stock_rag/market_providers.py`, `tests/test_market_providers.py`, `tests/fixtures/economy/market_us/`
- 추가 검증: auto_adjust=False·휴장·지수·native 송신 fake. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D4 D5 D10.

**Checkpoint:** 앞 단계의 수용 조건·전체 gate 결과와 spec/ADR 일치를 확인하고 다음 단계로 진행한다. 실제 live 미검증을 fixture 통과로 대체 보고하지 않는다.

## 18. feat(issues): link events to documents and instruments

- [x] 목적/수용 조건: 006과 구조화 공시/검토 설정 이슈 연결을 구현한다.
- 파일: `migrations/006_issues.sql`, `src/stock_rag/issues.py`, `tests/test_issues.py`, `tests/test_migrations.py`
- 추가 검증: 재수집·정정·다문서/다종목·날짜. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D6 D11.

## 19. feat(issues): calculate benchmark excess returns

- [x] 목적/수용 조건: 1/5/20 시장 거래일 계산·근거 bar IDs·결측 사유를 제공한다.
- 파일: `src/stock_rag/issue_returns.py`, `tests/test_issue_returns.py`, `tests/fixtures/economy/returns/`
- 추가 검증: 양 시장 literal oracle·휴일·결측·0 분모·split. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D6.

## 20. feat(answers): cite non-PDF document locations

- [x] 목적/수용 조건: Evidence부터 serializer·citation까지 HTML/XML locator와 nullable page를 지원하되 새 검색 경로는 아직 활성화하지 않는다.
- 파일: `src/stock_rag/domain.py`, `src/stock_rag/models.py`, `src/stock_rag/answer_validation.py`, `src/stock_rag/workflow_state.py`, `tests/test_contracts.py`, `docs/openapi.json`
- 추가 검증: 원문 quote·PDF page 유지·legacy checkpoint. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D8.

## 21. feat(retrieval): search multilingual document versions

- [x] 목적/수용 조건: 새 Evidence 필드·두 storage 검색·필터·latest ready를 연결한다.
- 파일: `src/stock_rag/domain.py`, `src/stock_rag/retrieval.py`, `src/stock_rag/workflow_state.py`, `tests/test_economy_retrieval.py`, `tests/test_contracts.py`
- 추가 검증: 한/영·필터 전처리·legacy·fingerprint·직렬화. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D7 D8.

## 22. feat(api): accept economy search filters compatibly

- [x] 목적/수용 조건: 새 입력·hash 호환·runtime 전달·OpenAPI를 한 계약으로 확장한다.
- 파일: `src/stock_rag/models.py`, `src/stock_rag/database.py`, `src/stock_rag/api_runtime.py`, `src/stock_rag/workflow_state.py`, `docs/openapi.json`, `tests/test_api.py`
- 추가 검증: 과거 hash retry·필터 변경 409·모순 필터 422. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D7 D8.

## 23. feat(answers): attach verified issue price movements

- [x] 목적/수용 조건: optional market context 의존성·서버 숫자 문단·market_moves를 연결한다.
- 파일: `src/stock_rag/api.py`, `src/stock_rag/api_runtime.py`, `src/stock_rag/interfaces.py`, `src/stock_rag/workflow.py`, `src/stock_rag/api_routes.py`, `src/stock_rag/models.py`, `src/stock_rag/workflow_state.py`, `tests/test_issue_api.py`, `docs/openapi.json`
- 추가 검증: fake generator 인용+숫자·null·retry 고정·기존 API 전체. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D6 D8.

**Checkpoint:** 앞 단계의 수용 조건·전체 gate 결과와 spec/ADR 일치를 확인하고 다음 단계로 진행한다. 실제 live 미검증을 fixture 통과로 대체 보고하지 않는다.

## 24. test(evaluation): cover cross-language economic questions

- [x] 목적/수용 조건: 19개 유지+14개 확장·정답 출처·로컬 측정 상태를 제공한다. 수동 --live 경로는 유지하고 이번에는 실행하지 않는다.
- 파일: `data/evaluation-economy.json`, `src/stock_rag/evaluation.py`, `src/stock_rag/cli.py`, `tests/test_evaluation.py`, `tests/fixtures/economy/evaluation/`
- 추가 검증: 교차 언어·정답 위치·미측정. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D7 D10.

## 25. feat(collection): coordinate isolated source runs

- [x] 목적/수용 조건: 007·registry·cursor·전체 수집·summary·overlap·lock을 연결한다.
- 파일: `migrations/007_collection_runs.sql`, `src/stock_rag/collection.py`, `src/stock_rag/settings.py`, `data/sources.json`, `tests/test_collection.py`, `tests/test_migrations.py`
- 추가 검증: 중간 실패·missing key·cursor·중복 실행. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D9 D11.

## 26. feat(cli): expose economy collection commands

- [x] 목적/수용 조건: collect/collect-link·source smoke 제한을 CLI에 연결한다.
- 파일: `src/stock_rag/cli.py`, `tests/test_collect_cli.py`, `.env.example`
- 추가 검증: CliRunner 전체 registry·출처 실패/skip·차단 domain·exit code. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D4 D9.

## 27. feat(schedule): generate weekday collection launch agents

- [x] 목적/수용 조건: Asia/Seoul host 검증·평일 07:00 plist 생성만 구현한다.
- 파일: `src/stock_rag/schedule.py`, `src/stock_rag/cli.py`, `tests/test_schedule.py`
- 추가 검증: plistlib·경로·weekday·시간·KST 아닌 경우 거부. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D9.

**Checkpoint:** 앞 단계의 수용 조건·전체 gate 결과와 spec/ADR 일치를 확인하고 다음 단계로 진행한다. 실제 live 미검증을 fixture 통과로 대체 보고하지 않는다.

## 28. docs(verification): record economy RAG validation results

- [x] 목적/수용 조건: 실제 최종 gate·평가 측정/미측정·정책 미확인·명령·FRED 고지를 기록한다.
- 파일: `README.md`, `docs/verification.md`, `docs/design.md`, `docs/plan.md`, `scripts/check.sh`
- 추가 검증: 전체 gate·skip 0·모든 SQL wheel 포함·문서 정합성. 위 focused 명령과 전체 gate를 통과한다.
- 진척 기준: D1 D11 D12 D13.

## 최종 완료·인계

- [x] D1–D13 traceability 표의 모든 검사 결과 확보. D1 계획 완료와 제품 D2–D12 완료를 구별한다.
- [ ] 다른 문맥의 reviewer가 diff·spec·test-plan만 보고 계약/정책/계산 경계를 검토한다. 작성자가 자기 검토를 독립 리뷰로 보고하지 않는다.
- [x] 실제 실행 HEAD, 전체 테스트 수·skip 0·Pyright errors 0·build 크기, 로컬 검색 실측 또는 미측정 이유를 기록한다.
- [x] 사용자 키를 사용하는 smoke, Gemini 실호출, UI/배포는 실행하지 않는다. 기존 docs의 live 평가 명령은 이번 경계와 모순되지 않게 역사적 기록으로 분리한다.
- [x] git status clean, hook 우회 없음, 브랜치 확인, push 없음. 이 worktree는 다음 구현자가 사용하므로 제거하지 않는다.

## 위험과 미확인 사실

정확한 외부 정책·endpoint·무료 quota·라이브러리 버전 조합의 미확인 목록은 ADR 0004가 원본이다. 실제 발표일이 없는 통계는 잘못된 날짜를 넣지 않고 skip한다. 시세 라이브러리 내부 요청은 정책 transport로 제어할 수 없으므로 terms 검토를 승인한 provider만 실행한다(economy-design 참조). 데이터 부족으로 20거래일 수익률이 unavailable인 상태와 구현 누락을 구별한다. 기존 모델의 실제 교차 언어 품질은 로컬 평가 전까지 미측정이다.

## 계획 단계 검증 기록 (2026-12-11)

애플리케이션 코드·migration·pyproject.toml·uv.lock은 변경하지 않았다. hstack doctor는 git/gh 포함 통과했다. compose db를 시작하고 기존 HEAD 7795598의 코드에 계획 문서만 추가한 상태에서 `TEST_DATABASE_URL=postgresql://stock_rag:local-rag-password@127.0.0.1:55432/stock_rag scripts/check.sh`를 실행했다. 실행 환경은 uv가 선택한 Python 3.13.16이었다. Ruff lint/format 통과, Pyright 0 errors/0 warnings, pytest 41 passed(9.05s), skip 0, uv build 통과, 당시 dist 합계 194,553 bytes, wheel migration 포함 확인. 문서 후속 교정 이전 artifact 크기이며 최종 문서 크기의 측정값으로 쓰지 않는다. Python 3.12의 신규 dependency 조합이나 새 경제 기능을 검증한 결과는 아니다. 실제 Gemini·외부 데이터 API smoke·검색 실측은 실행하지 않았다.

독립 문맥 reviewer가 D1–D13 누락은 발견하지 않았고, 비PDF citation보다 검색이 먼저 활성화되는 순서와 ready index 없는 legacy 제외를 지적했다. 계획에서 citation 계약을 먼저 배치하고 현재 fingerprint의 ready 대체 index가 있을 때만 legacy를 제외하도록 수정했다.
