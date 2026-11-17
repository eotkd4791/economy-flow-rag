# API 구성과 요청 처리를 분리한다

## 목표와 완료 기준
사용자가 승인한 범위는 api.py의 책임 분리다. 하나의 create_app 안에 섞인 자원 수명주기·인증/로그/오류·endpoint 등록을 네 파일로 나누어 읽기 쉽게 한다.

- api.py에는 공개 create_app(settings, generator, inference, retriever)와 앱 조립 순서만 남긴다.
- api_runtime.py는 Runtime, 자원 생성/종료, runtime 의존성을 소유한다.
- api_http.py는 인증·request context·구조화 로그·오류 응답 등록을 소유한다.
- api_routes.py는 health·thread/message·preferences endpoint 등록과 기존 요청 실행 순서를 소유한다.
- API 경로·요청/응답 schema·status code·Bearer 인증·소유권·idempotency·lock·checkpoint·재시도·timeout·cleanup 동작을 보존한다. OpenAPI JSON은 기준 문서와 완전히 같아야 한다.
- ingestion·retrieval·workflow·Gemini adapter는 변경하지 않는다. 새 service/repository 계층이나 전역 앱 설정은 만들지 않는다.

## 설계와 의존 방향
api.py → api_runtime.py / api_http.py / api_routes.py.
api_runtime.py → api_http.py의 동일한 logger와 JsonFormatter, 기존 DB/model/workflow.
api_routes.py → api_runtime.py의 Runtime 의존성 및 api_http.py의 앱별 인증 의존성.
api_http.py는 api.py나 api_runtime.py를 import하지 않는다. request ContextVar와 logger는 한 모듈에서만 정의한다.

공개 factory의 의존성 주입 인자와 앱별 closure를 유지한다. app별 token map/DSN/생성기/검색기를 전역으로 옮기지 않는다. endpoint 함수 이름과 등록 순서를 유지해 OpenAPI operation ID를 보존한다. message의 lock → claim → replay/graph → complete 순서와 durability='sync'를 그대로 옮긴다.

## 테스트 계획
리팩터링 전 기존 PostgreSQL 통합 테스트를 green으로 고정한다. 부족한 HTTP 계약은 characterization으로 추가한다: 기준 OpenAPI 비교, request ID와 오류 envelope, health 익명 접근/준비 상태, timeout 오류 status, 앱별 인증 설정과 resource cleanup. 실제 Gemini 호출은 필요하지 않다.
각 추출 단계 뒤 Ruff·mypy·basedpyright 오류 검사와 API 계약 테스트를 실행한다. 최종 verifier는 전체 테스트·패키지 빌드·기준 OpenAPI 비교를 실행한다. API/CLI import 경로와 schema 명령도 확인한다. 화면이 없는 API 변경이므로 UI 영상은 대상이 아니다.

## 예상 커밋과 실행 순서
1. test(api): pin HTTP contracts before module extraction — 문서와 누락된 계약 테스트를 먼저 green으로 고정.
2. refactor(api): extract shared HTTP policies — 인증·context·로그·오류를 옮기고 검증.
3. refactor(api): extract runtime lifecycle and dependency — Runtime과 lifespan을 옮기고 검증.
4. refactor(api): separate route registration from app assembly — endpoint를 옮기고 읽기 안내를 갱신.

각 단계는 새 hustle-agent가 맡고 부모가 diff를 확인한다. 로컬 커밋까지 수행한다. 원격 저장소가 없어 PR 게시는 skip하며 원격 저장소를 임의로 생성하지 않는다.

런타임이 공통 logger와 formatter를 사용하므로 HTTP 정책을 먼저 추출한다. 이렇게 하면 중간 커밋에서도 순환 import나 임시 주입 인터페이스가 필요하지 않다.
