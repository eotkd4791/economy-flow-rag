# ADR 0005: 증권사 PDF 리포트 경로를 제거한다

- 상태: 채택 (2026-12-14)
- 맥락: 이 프로젝트는 하나증권 리포트 3건을 색인하는 PDF Q&A로 시작했다. 이후 DART·EDGAR·ECOS·FRED·중앙은행·수동 링크가 `documents` 모델로 들어오면서 PDF 경로는 `reports`·`report_chunks` 테이블, `ingest` 명령, `data/reports.json`, `brokerage_pdf` 출처 유형, 하나증권 평가 사례 15건으로 남았다. 이 잔재 때문에 경제 흐름 RAG가 아니라 종목 리포트 RAG처럼 읽히고, 검색은 매 질문마다 두 저장소를 모두 조회했다. 하나증권 약관은 `unverified`라 자동 수집 대상도 아니었다.
- 결정: PDF 리포트 경로를 코드·데이터·문서에서 모두 제거한다. 이력은 Git에 남는다.
  - 제거: `sources/brokerage.py`, `ingestion.py`(청크 분할 `chunk_page`만 `document_ingestion.py`로 이동), `ingest` 명령, `data/reports.json`, `data/evaluation.json`과 하나증권 평가 사례 15건(근거 부족 3건과 프롬프트 인젝션 1건은 `data/evaluation-economy.json`의 앞 4건으로 유지), `docs/corpus.md`, `brokerage_pdf` 출처 유형, `sources.json`의 `brokers`, `retrieve`의 `reports` 조회.
  - `009_drop_legacy_pdf.sql`: `brokerage_pdf` 문서 버전과 연결된 이슈 문서·색인·청크를 지우고, `legacy_document_links`·`report_chunks`·`reports` 테이블을 삭제하며, `document_versions.source_type` CHECK에서 `brokerage_pdf`를 뺀다. 이전 migration은 고치지 않는다.
  - 유지: 응답 필드 이름 `report_id`·`page`, `pdfplumber`(중앙은행 PDF), 기존 checkpoint 호환. 필드 이름 변경은 별도 리팩터링이다.
- 대안:
  - 범용 PDF 경로를 남긴다: 호출하는 출처가 없고, 중앙은행 PDF는 이미 `central_bank` 어댑터가 `documents` 모델로 처리한다. 쓰지 않는 두 번째 저장소와 검색 분기를 계속 유지해야 한다.
  - 코드는 남기고 설정만 비운다: 제거 목적(프로젝트 정체성 정리)을 달성하지 못하고, 아무도 실행하지 않는 코드가 테스트 비용만 만든다.
- 결과:
  - 되돌릴 수 없는 변경이다. 기존 DB의 PDF 리포트 색인과 `reports` 데이터는 migration이 삭제하므로 필요하면 적용 전에 백업한다. 다시 필요하면 Git 이력의 코드를 복원하고 새 migration을 만든다.
  - `ingest` 명령과 `brokerage_pdf` 출처 유형이 사라진다. `source_types`에 이를 넣은 요청은 422가 되고, `sources.json`에 `brokers` 키가 남아 있으면 설정 오류(종료 코드 2)다. 새 클론은 `collect`로 데이터를 채운다.
  - `MessageInput.source_types` 상한이 7에서 6으로, OpenAPI 스냅샷이 함께 바뀐다.
  - 평가셋은 `data/evaluation-economy.json` 17건뿐이다. 제거 전 측정값(Recall@5 1.00, MRR 0.8556)은 이 경로의 기록이며 새 평가와 비교하지 않는다.
  - 기존 `Evidence`·`Citation`의 `report_id`는 문서 버전 ID를 가리키는 이름으로 남는다.
