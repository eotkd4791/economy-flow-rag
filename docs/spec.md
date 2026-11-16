# 주식 리포트 RAG 명세

## 목표와 완료 기준
공개 한국어 증권사 리포트의 근거를 찾아 답변하고 대화와 명시적 선호를 기억한다. 준비를 마친 사용자가 60분 동안 실제 코드를 읽고 실행할 수 있어야 한다.

1. 증권사 공식 PDF 3건 이상을 수집한다. 같은 기업의 다른 발행일을 포함한다. SHA-256·처리 버전으로 중복을 막고 완료 문서만 검색한다.
2. 로컬 EmbeddingGemma와 Qwen3 Reranker GGUF를 재사용한다. 문서와 질문의 모델·차원을 검증한다. 검색은 PostgreSQL 키워드·pgvector 정확 검색 → RRF 20개 → 로컬 재평가 최대 5개다.
3. 답변에는 문서 ID·증권사·발행일·페이지·원문 URL·발췌가 있다. 존재하지 않는 근거·원문에 없는 발췌는 거절한다. 부족한 근거는 insufficient_evidence로 반환한다.
4. 같은 대화의 후속 질문과 프로세스 재시작 복원을 지원한다. 명시적 설명 길이·난이도 선호를 새 대화에서도 반영하고 수정·삭제할 수 있다.
5. Bearer 인증·소유권 확인·요청 멱등성·대화별 동시 실행 차단·제한된 재시도·타임아웃·구조화 로그가 동작한다.
6. 원문 페이지와 대조한 15개 이상 평가 질문, 실행 가능한 검증 명령, 60분 코드 탐색 가이드를 제공한다.

## 제외
웹 UI, 클라우드 배포, 자동 매매, 실시간 시세, 자동 웹 탐색, OCR, 유료 API 자동 전환. 이 서비스는 수집된 보고서의 내용을 설명한다. 실제 수익률이나 투자 적합성을 판단하지 않는다.

## 테스트 경계와 계획
- 모델 HTTP adapter: 실제 로컬 모델의 차원·정규화·재평가, 장애 및 입력 한도. Gemini 실호출은 사용 가능한 키가 있을 때만 별도로 실행한다.
- 수집 CLI와 retrieval: 실제 PostgreSQL에서 중복·실패 미노출·기업/날짜 필터·결과와 페이지 추적.
- HTTP API: 인증·다른 사용자 접근 차단·선호 CRUD·중복 메시지·동시 실행·에러 형식·대화 복원.
- 답변 workflow: 출처 ID와 발췌 검증·한 번 재생성·근거 부족·문서 지시문 분리.
- 평가: Recall@5·MRR·숫자/단위/날짜·보류·문서 주입 시나리오. 자동 출처 검사와 의미적 정답 판독을 구분한다.

## 예상 커밋과 순서
1. docs(rag): define learning and acceptance contracts
2. feat(inference): serve cached local embedding and reranking models
3. feat(ingestion): index report PDFs in PostgreSQL
4. feat(rag): add grounded answers and persistent memory
5. test(rag): verify reliability and add the learning guide

각 단계는 의존하는 단계 완료 후 검증한다. 최초 구현 요청에서는 commit/push하지 않았고, 후속 `fmcm` 요청에 따라 이 프로젝트 폴더만 Git 저장소로 초기화해 논리별 커밋한다. push는 요청되지 않았다.
