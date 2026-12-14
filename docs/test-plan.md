# 경제 RAG 테스트 계획

상태: 2026-12-11 구현됨. 실행 결과는 verification.md에 있다. 테스트와 평가에서 실제 Gemini 호출은 금지한다. 테스트 통과와 live 공급자 호환성은 별도 증거다.

## 공통 실행과 완료 gate

```bash
uv sync --frozen --python 3.12
scripts/compose.sh up -d db
scripts/compose.sh exec -T db pg_isready -U economy_flow_rag -d economy_flow_rag
export TEST_DATABASE_URL=postgresql://economy_flow_rag:local-rag-password@127.0.0.1:55432/economy_flow_rag
scripts/check.sh
```

DB는 실제 Postgres이며 테스트별 무작위 schema 생성·삭제만 한다. 기존 volume·사용자 테이블을 reset하거나 down -v하지 않는다. 전체 gate는 Ruff lint/format, Pyright 0 errors(경고 별도 보고), pytest 실패 0·skip 0, uv build, migration 포함·dist 100 MiB 상한이다. TEST_DATABASE_URL 누락은 전체 check에서 즉시 실패한다. pytest JUnit을 임시 artifact에 출력해 skipped 총합 0을 기계적으로 검사한다. 각 구현 commit마다 focused test 후 전체 check를 통과시킨다.

## D1–D13 추적표

아래 focused 명령은 `uv run pytest -q <파일>`로 실행한다. fixtures는 `tests/fixtures/economy/`에 저장하며 실제 비밀·외부 데이터의 재배포를 피한 최소 synthetic 데이터와 provenance manifest를 둔다.

| 기준 | 구체 테스트·assertion | 파일/명령 |
| --- | --- | --- |
| D1 | 모든 D ID가 spec/test-plan/plan에 존재, 상대 링크 유효, spec·ADR의 source_type/가격 기준/정책/스케줄 일치 수동 검토. | `git diff --check`; `rg 'D[0-9]+' docs/{spec,test-plan,plan}.md` |
| D2 | 필수값 각각 누락·빈 본문·잘못된 language/hash/종목 거부; 빈 instruments 허용; 동일 URL+hash 재수집/동시 수집 한 버전, 변경 본문 두 버전·과거 citation 조회, 다른 URL 동일 본문 별도 저장. | `tests/test_documents.py`, `tests/test_document_ingestion.py` |
| D3 | 아래 6종 parser fixture 목록 전부 실행, 실제 expected metadata·본문·위치 비교; API error를 문서로 저장하지 않음. | `tests/test_sources_dart.py`, `test_sources_edgar.py`, `test_sources_ecos.py`, `test_sources_fred.py`, `test_sources_central_bank.py`, `test_sources_manual.py` |
| D4 | Allow/Disallow/404/403/5xx/timeout/캐시 만료, redirect마다 재검사, fake clock으로 동일 도메인 및 SEC host 그룹 간격, 429/backoff, 차단 도메인·위장 suffix·subdomain 자동 거부, skip 로그 reason과 키 비노출. | `tests/test_collection_policy.py`, `tests/test_policy_transport.py` |
| D5 | 각 시세 provider OHLCV mapping, 휴장일 없음·결측 미보간·0 volume/잘못된 가격; 일별 중복 제거·revision 보존. ECOS 네 영역·FRED 단위/주기/발표일·관측일 분리, 발표일 없는 응답 거부. | `tests/test_market_data.py`, `tests/test_market_providers.py`, `tests/test_macro_data.py` |
| D6 | issue 저장·문서/종목 연결·중복 방지, 양 시장 1/5/20일 수익률·초과수익률 아래 손계산 oracle; 휴일·정지·미래·분할·지수 결측 처리. | `tests/test_issues.py`, `tests/test_issue_returns.py` |
| D7 | 실제 DB+fake embedding으로 필터가 두 후보 경로 전에 적용됨, 한/영 lexical, 최신 ready·fingerprint 격리·embedding 실패 시 이전 ready 유지. 평가셋 정답 출처·version/locator 유효성. | `tests/test_economy_retrieval.py`, `tests/test_evaluation.py`; 아래 로컬 평가 명령 |
| D8 | create_app(generator=fake, inference=fake, retriever=...)로 issue 질문에 원문 citation과 계산된 숫자·근거 bar IDs; 잘못된 quote·근거 없음·결측 등락. 기존 API 전체 및 legacy checkpoint·과거 request hash retry·새 필터 충돌 409. | `tests/test_issue_api.py`, `tests/test_api.py`, `tests/test_contracts.py`, `tests/test_gemini.py` |
| D9 | Typer CliRunner+fake registry로 전체 adapter 실행, 중간 실패 후 계속, missing keys skip·요약 counts·exit code·cursor 실패 비전진·중복 run lock. plistlib로 weekdays 1..5/07:00/절대 경로·RunAtLoad=false 확인, KST 아닌 host 생성 실패. | `tests/test_collect_cli.py`, `tests/test_schedule.py`; `plutil -lint <generated.plist>` |
| D10 | 외부 DNS/socket connect·connect_ex/async·httpx/requests/curl_cffi outbound를 실제 송신 전 실패시키는 sentinel. 테스트 DB loopback:55432와 event-loop 내부 AF_UNIX만 허용, 다른 localhost port도 거부. Gemini SDK 테스트는 MockTransport만 허용, 앱/평가는 fake generator 강제. | `tests/conftest.py`, `tests/test_network_guard.py`; 전체 pytest에서 autouse 적용 |
| D11 | 빈 schema→migrate 두 번, 001–003 데이터→신규 migration, 기존 ID·checkpoint 보존. 009가 PDF 리포트 행·테이블을 지우고 CHECK를 좁힌다. wheel에 모든 001–009 SQL 포함. DB 테스트 skip 0, 검사 전체 성공. | `tests/test_migrations.py`; `TEST_DATABASE_URL=... scripts/check.sh` |
| D12 | 실제 실행 HEAD·명령·통과/skip/error 수·artifact 크기·fixture/smoke/검색 측정 경계를 README/verification에 기록. 28 passed/mypy를 현재 검증 근거로 쓰지 않음. | `rg -n '28 passed|mypy|Pyright|skip|미측정' README.md docs/verification.md` 및 실제 로그 대조 |
| D13 | 목적별 commit, refactor 분리·영어 subject, 브랜치와 remote 없음 확인, hook 정상 실행. | `git branch --show-current`; `git log --oneline`; `git status --short`; `git remote -v` |

## Adapter fixture 세부 목록

- DART: 검색 JSON pagination·corp_code/stock_code/rcept_dt/rcept_no, 원문 ZIP/XML, 정정 공시, 빈 결과·020·비정상 XML·ZIP path traversal. 원본 URL은 공시 viewer, 다운로드 key URL은 저장하지 않는다.
- EDGAR: submissions recent/past file pagination, 10자리 CIK·accession·primaryDocument, 10-K/10-Q/8-K HTML·발행일·ticker mapping, 403/429. discovery 날짜와 본문 metadata 일치.
- ECOS: 통계표/항목 catalog와 StatisticSearch synthetic JSON, 금리/물가/환율/주택가격 각각 series·단위·주기·관측 기간, 별도 release metadata fixture, 빈 값·오류. 검증 전 실제 ECOS 응답이라고 이름 붙이지 않는다.
- FRED: series metadata, observations·release date·vintage fixture, `.` 결측, 수정치·pagination·429, source attribution. 관측일을 발표일로 대입한 fixture는 실패해야 한다.
- 중앙은행: BOK와 Fed 각각 HTML·PDF, 제목·언어·발행일·section/page, 본문 없는 HTML·스캔 PDF 거부. Fed calendar discovery와 문서 links도 fixture로 검증한다.
- 수동 HTML: 입력 URL 한 건만 요청, navigation/script 제거, section locator·언어·발행일, 날짜 없는 경우 metadata 요구, outgoing link 미탐색·차단 접근 미우회.
- 시장 데이터: FDR/pykrx/yfinance 각각 저장된 표 형태 fixture; KRX/US 종목과 KOSPI/S&P500, split·0 volume·휴장·중간 결측·최신 미완료 일봉 제외. 단위·환율 변환 없이 동일 시장 통화로 비교.

## 수익률 손계산 oracle

독립 fixture에 기준일 C0=100, benchmark B0=1000과 이후 시장 거래일 20개를 명시한다. 1일 C=110/B=1020 → 10%, 2%, 초과 8%p; 5일 C=90/B=1050 → −10%, 5%, 초과 −15%p; 20일 C=120/B=1100 → 20%, 10%, 초과 10%p. 기대값은 literal Decimal이며 구현 함수를 호출해 기대값을 만들지 않는다. KRX/US 날짜 fixture를 각각 적용하고 금요일 이슈·주말 이슈·시장별 휴일을 별도 검사한다. 소수 출력 반올림(소수점 2자리)과 계산 원값을 구분한다. 중간 종목 bar가 없으면 해당 horizon unavailable이며 거래일을 압축하지 않는다.

## 검색 평가와 금지 경계

평가 사례는 최소 14개이며 6 source_type별 최소 2개를 둔다(하나증권 사례 15건을 제거하고 근거 부족 3건과 프롬프트 인젝션 1건은 유지했다. ADR 0005). 추가 사례에 한→영·영→한 각각 2개 이상, 혼합 질문, 출처/종목/날짜 필터, 근거 부족·문서 내 지시 공격을 포함한다. expected는 source_url+content_sha256+locator를 모두 요구하며, 하나라도 없으면 평가가 KeyError로 실패한다. fake embedding 테스트는 지표 실측으로 보고하지 않는다.

로컬 모델 서버가 준비되면 synthetic corpus를 별도 평가 schema에 index한 뒤 아래 명령을 실행하고 corpus/model fingerprint·양성 표본 수·Recall@5·MRR·complete 여부를 기록한다. 미준비면 결과의 measurement_status=not_measured, reason을 기록하고 점수를 0이나 과거 성적으로 채우지 않는다. 이는 pytest skip이 아니다.

```bash
uv run economy-flow-rag evaluate --fixture data/evaluation-economy.json --output data/evaluation-results-economy.json
```

평가의 기존 `--live`는 수동 사용을 위해 유지하되 경제 RAG 작업과 테스트에서는 실행하지 않는다. 테스트는 네트워크 guard로 실제 Gemini 송신을 차단한다. 로컬 모델 평가는 외부 API 네트워크 허용과 다르며 pytest 밖에서 별도로 수행한다. 외부 데이터 smoke는 미래 수동 명령 `economy-flow-rag collect --source SOURCE_ID --smoke --maximum 1`로만 실행하고 이번에는 실행하지 않는다. 이 명령도 같은 policy 경계를 통과하며 Gemini는 사용하지 않는다.

## 시나리오 평가 (S1–S5, E1–E3)

기능 사례는 [data/evaluation-scenarios.json](../data/evaluation-scenarios.json), 문서·이슈 연결·시세 world는 `tests/fixtures/economy/evaluation/scenario_world.json`이다. world는 기존 `corpus.json`에 문서를 더하고 KRX 일봉(KB금융, SK하이닉스, KOSPI)과 휴장일(설 연휴 2/16–18, 3/2)을 정의한다. 시세는 주요 날짜만 값을 정하고 나머지는 평평한 synthetic이다(provenance.json). 사례의 `expected_moves`는 world의 종가에서 손으로 계산했고 `compute_moves`로 만들지 않았다. 예: SK하이닉스 FOMC(2026-01) 1거래일은 C0(1/28)=210,000, C1(1/29)=213,000이라 (213,000/210,000−1)×100=1.4286→1.43%, KOSPI 2,500→2,510이라 0.40%, 초과 1.4286−0.40=1.0286→1.03%p다.

```bash
# pytest(fake generator, 네트워크 차단): judge 단위 테스트와 fixture 정합성, 사례 2건 end-to-end(oracle 일치), 한도·거절 중단, schema 삭제
uv run pytest -q tests/test_scenario_evaluation.py
# 로컬 모델 서버만 켠 dry run: 검색까지만 실행하고 판정하지 않는다(measurement_status=retrieval_only)
uv run economy-flow-rag evaluate-scenarios --output data/evaluation-results-scenarios.json
# 실제 Gemini 기준선(무료 등급, 사례는 순차 실행): GEMINI_API_KEY 필요
uv run economy-flow-rag evaluate-scenarios --live --output data/evaluation-results-scenarios.json
```

runner는 `settings.database_url` 안에 `scenario_<hex>` schema를 만들어 migrate, 문서 색인(로컬 임베딩), 시세·이슈 저장을 하고 사례의 턴을 같은 thread에서 `build_workflow`로 실행한 뒤 schema를 지운다(실패해도). 결과 파일은 사례마다 갱신하며 끝나기 전에는 `complete:false`다. Gemini가 429로 재시도를 마치면 남은 사례를 `not_measured`로 표시하고 멈추고, 키 누락·거절도 우회 없이 멈춘다. 재시도 뒤에도 남는 5xx와 그 밖의 생성 오류는 그 사례를 `error`로 기록하고 계속한다. `error` 사례는 판정한 사례(`cases`)에 세지 않고 시나리오별·전체 `errors`로 따로 보고하며, 하나라도 있으면 `measurement_status`는 `partial`이다. 임베딩 서버가 없으면 `not_measured`다. 결과는 사례마다 `usage`(`calls`, `input_tokens`, `output_tokens`)와 전체 합계 `usage`를 기록한다. 실행 동안 `economy_flow_rag.gemini`·`economy_flow_rag.anthropic_model` 로거의 호출 로그(`gemini_call`, `model_call`)를 handler로 모아 더하며, 토큰 수가 없으면 0으로 세되 호출은 센다. 검색 전용 실행은 0이다. 토큰 수의 의미는 모델마다 다르다: Gemini `output_tokens`는 `candidates_token_count`라서 thinking 토큰(`thoughts_token_count`)을 포함하지 않고, Claude `output_tokens`는 thinking 토큰을 포함한다. 두 모델의 출력 토큰을 직접 비교하지 않는다.

검색은 사례의 `as_of`보다 늦은 문서(예: 2/11 CPI)를 제외하고, S1의 "어제"는 코드가 발행일 범위로 바꾼다(retrieval-only 기대 URL 7건 중 7건). S1의 "새 소식과 배경을 섞지 않음"은 새 소식 문서를 모두 인용했는지로만 판정하고 구간 구분 자체는 사람이 본다.

## 구현 전 기준선

현재 `tests/test_api.py`와 `tests/test_ingestion.py`는 TEST_DATABASE_URL 없으면 skip한다. 현재 check.sh는 skip 0을 강제하지 않으며 전역 네트워크 차단 fixture도 없다. 따라서 새 검증 규칙을 먼저 도입한다. 계획 단계에서는 애플리케이션 테스트 완료를 주장하지 않고 문서 정합성과 코드 읽기 증거만 검증한다.
