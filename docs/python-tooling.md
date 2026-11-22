# Python 검사 도구 통일

## 완료 기준과 설계

사용자가 승인한 범위는 mypy와 basedpyright를 제거하고 Pyright와 Ruff로 통일하는 것이다. 개발 의존성, uv.lock, 검사 스크립트, README를 함께 갱신한다. 애플리케이션 코드는 변경하지 않는다.

타입 검사는 `[tool.pyright]`의 standard 모드를 사용하고, lint와 format은 기존 Ruff 규칙을 유지한다. 기존 Python 3.12, .venv, stubs와 src·tests·scripts/smoke_live.py 검사 범위를 유지한다. basedpyright 전용 failOnWarnings 설정은 제거한다. 기존 mypy strict와 basedpyright recommended의 진단 집합은 Pyright standard와 다르다.

과거 타입 수정 문서는 당시 도구와 검증 결과를 기록한 이력이므로 보존한다.

## 검증과 변경 단위

uv lock과 uv sync --frozen으로 의존성 일치를 확인한다. scripts/check.sh로 Ruff, Pyright, pytest, 패키지 빌드와 migration 포함 검사를 수행한다. DB 테스트 skip 여부는 별도로 기록한다.

커밋 단위: `chore(tooling): replace mypy and basedpyright with pyright`. 설정·의존성·검사 스크립트·문서를 하나의 변경으로 묶는다.

## 검증 결과

- uv lock: Pyright 1.1.414로 고정됐고 mypy·basedpyright와 불필요한 전이 의존성이 제거됐다.
- scripts/check.sh: uv sync --frozen, Ruff lint·format, Pyright(0 errors, 0 warnings), pytest(24 passed, 17 skipped), sdist·wheel 빌드, wheel migration 포함 검사 통과.
- TEST_DATABASE_URL 미설정으로 PostgreSQL 통합 테스트 17개가 skip됐다.
- 빌드 산출물 합계는 172,979 bytes로 기존 100 MiB 제한 이내다.
