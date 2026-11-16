# ADR 0001: 모델은 로컬에서 재사용하고 검색 데이터는 PostgreSQL에 저장한다

- 상태: 승인
- 맥락: 설치된 QMD는 GGUF 모델과 SQLite 검색을 함께 제공한다. 학습 목표는 PostgreSQL·pgvector 검색 코드를 이해하는 것이며 API 비용을 피해야 한다.
- 결정: QMD가 받은 EmbeddingGemma/Qwen3 파일만 읽기 전용 재사용한다. 별도 llama.cpp 서버가 추론하고 PostgreSQL이 검색·업무 데이터를 소유한다. Gemini 무료 등급은 질문 해석과 생성만 담당한다.
- 대안: QMD 전체 검색은 구현량이 작지만 pgvector 학습을 대체한다. 내부 함수 import는 설치 버전에 결합된다. 모델 다운로드부터 다시 시작하면 이미 보유한 파일을 중복 관리한다.
- 결과: 모델 serving 책임과 런타임 설치가 추가된다. QMD 업그레이드와 인덱스는 독립적이며 모델 해시와 embedding 처리 버전 변경 시 재수집이 필요하다.
