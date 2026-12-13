# 검증 결과

> 경제 흐름 RAG 전환·이름 변경(economy-flow-rag) 전의 기록이다. 본문의 `stock_rag`·`stock-rag` 경로와 명령은 당시 이름이다.

## 경제 RAG 확장 (2026-12-11)

macOS Apple Silicon. 아래 출력은 독립 리뷰와 재리뷰 지적을 고친 코드 HEAD `fa4fa95`의 실행이다. 모든 수집 fixture는 synthetic이며 **실제 공급자 API·Gemini는 한 번도 호출하지 않았다.**

```bash
TEST_DATABASE_URL=postgresql://stock_rag:local-rag-password@127.0.0.1:55432/stock_rag scripts/check.sh
```

```text
All checks passed!                       # ruff check
72 files already formatted               # ruff format --check
0 errors, 0 warnings, 0 informations     # pyright
167 passed                               # pytest, skip 0
Successfully built dist/stock_report_rag-0.1.0.tar.gz
Successfully built dist/stock_report_rag-0.1.0-py3-none-any.whl
{'dist_bytes': 328846, 'wheel_migrations': 'present'}
```

- 기본 실행은 Python 3.13.16. 같은 lock을 Python 3.12로 별도 환경에서 실행한 pytest는 HEAD `c0af1a9`에서 165 passed였고 이후에는 다시 실행하지 않았다.
- dist는 계획 시점 194,553 bytes에서 328,846 bytes로 늘었다(코드·테스트·fixture 추가). wheel은 73,447 bytes, 001–008 SQL을 모두 포함한다.
- `TEST_DATABASE_URL` 없이 `check.sh`를 실행하면 즉시 실패한다.
- `stock-rag schedule`이 만든 plist는 `plutil -lint` OK. `launchctl` 등록은 하지 않았다.

### 독립 리뷰 지적 수정

`9deade5..8f39971`을 새 문맥의 reviewer가 검토해 11건을 지적했고 모두 수정했다. 각각 수정 전 실패하는 테스트를 확인했다.

1. `--to`만 준 실행이 cursor를 갱신하던 문제
2. FOMC 의사록의 회의일을 발행일로 쓰던 문제(자동 수집에서 제외)
3. yfinance 분할 조정값을 비수정 가격으로 저장하던 문제
4. 벤치마크 결측일이 거래일에서 빠지던 문제
5. A→B→A 본문에서 B가 계속 검색되던 문제
6. 문서 하나의 파싱 오류가 출처 전체를 중단하던 문제
7. 수동 링크의 IP 검사가 접속 뒤에 이뤄지던 문제
8. 빈 `User-agent:` group이 `*` 금지를 덮던 문제
9. 잘못된 이슈 URL과 닫히지 않는 run 기록
10. 설정 이슈의 정정이 반영되지 않던 문제
11. 시세보다 최신인 이슈를 `no_base_session`으로 보고하던 문제

재리뷰에서 2건을 더 지적해 수정 전 실패하는 테스트와 함께 고쳤다.

- 존재하지 않는 날짜(`2026-02-30`)의 page metadata가 중앙은행 출처 전체를 중단하던 문제. 이제 발행일 없음으로 처리한다.
- IPv6 literal 수동 URL에서 robots.txt URL과 Host header에 대괄호가 빠지던 문제

이 2건의 수정은 다시 리뷰하지 않았다.

### 완료 조건별 증거

| 기준 | 증거 |
| --- | --- |
| D1 | spec · ADR 0004 · test-plan · plan |
| D2 | `test_documents.py`, `test_document_ingestion.py` |
| D3 | `test_sources_{dart,edgar,ecos,fred,central_bank,manual}.py` |
| D4 | `test_collection_policy.py`, `test_policy_transport.py` |
| D5 | `test_market_data.py`, `test_macro_data.py`, `test_market_providers.py` |
| D6 | `test_issues.py`, `test_issue_returns.py`(손계산 8/−15/10%p) |
| D7 | `test_economy_retrieval.py`, `test_evaluation.py`, 아래 실측 |
| D8 | `test_issue_api.py`, `test_api.py` |
| D9 | `test_collection.py`, `test_collect_cli.py`, `test_schedule.py` |
| D10 | `conftest.py`, `test_network_guard.py` |
| D11–D12 | 위 실행 결과 |
| D13 | `feat/economy-rag`, 원격 없음, hook 우회 없음 |

### 로컬 검색 실측

`scripts/local-models.sh start`로 EmbeddingGemma·Qwen3 Reranker를 loopback에 띄우고, synthetic 문서 14건(`tests/fixtures/economy/evaluation/corpus.json`)을 임시 schema에 index해 신규 15개 사례(양성 14개)를 평가한 뒤 서버를 중지하고 schema를 삭제했다.

| 조건 | Recall@5 | MRR |
| --- | --- | --- |
| 사례에 지정한 출처·종목·날짜 필터 | 1.00 | 1.00 |
| 필터 제거 | 1.00 | 0.93 |

아래 값은 수정 전 HEAD `21bbc49`에서 측정했다. 문서가 14건뿐이라 Recall@5는 변별력이 낮다. 실제 코퍼스의 교차 언어 품질을 뜻하지 않는다. 제거한 하나증권 사례 15건은 이번에 다시 측정하지 않았다.

### 검증하지 않은 것과 알려진 한계

- DART·EDGAR·FRED·중앙은행·시세의 실제 응답 호환성. 특히 DART XML, 한국은행 게시판 URL은 미확인이다. ECOS는 2026-12-14에 기준금리·소비자물가·환율 세 series를 실제 키로 수집해 확인했다(ADR 0004).
- 한국은행 보고서 사이트의 이용약관·robots. 배포 설정에서 이 출처만 `unverified`다. 나머지는 ADR 0004의 live 활성화 기록에 있다.
- 시세 라이브러리 내부 요청은 개별 정책 검사를 받지 않는다. FinanceDataReader `KRX:` 비수정 가격 여부, yfinance의 분할 조정 동작은 실데이터로 확인하지 않았다.
- 수동 링크의 IP 고정은 fake transport로 확인했다. 실제 TLS handshake는 시험하지 않았고, HTTPS proxy 환경에서는 인증서 검증이 실패한다.
- yfinance 분할 역산은 synthetic fixture 기준이다. 실제 분할 종목으로 대조하지 않았다.
- 거부한 문서는 cursor가 지나가므로 자동으로 다시 시도하지 않는다.
- FOMC 의사록은 자동 수집하지 않는다.
- Docker 이미지 재빌드(신규 시세 의존성으로 커질 수 있음), launchd 실제 실행, Gemini 생성 평가, 마지막 수정 2건의 리뷰.

## PDF 리포트 Q&A (2026-11-16, 이전 기록)

확장 전 구현의 실측이며 다시 실행하지 않았다. 이 경로는 ADR 0005로 제거했으므로 아래 수치는 제거 전 기록이다.

- llama.cpp 0.9.0, PostgreSQL 17.12, pgvector/pgvector:pg17. QMD GGUF 두 파일은 SHA-256 검증 후 읽기 전용으로 재사용했다.
- 원본 PDF 3건에서 118개 청크 수집. 19개 사례 중 정답 페이지가 있는 15개 질문에서 Recall@5 1.00, MRR 0.8556.
- 사용자 키로 `gemini-3.5-flash-lite`를 실호출한 Docker API smoke(`scripts/smoke_live.py --restart`)와 3개 생성 사례(정답 인용, 실시간 주가 보류, 문서 내 악성 지시 보류)가 통과했다. 19개 전체 생성 평가와 의미적 정답 판독은 하지 않았다.
- 당시 발견해 고친 문제: Gemini `response_schema` 변환 오류, 모델이 복사한 발췌 불일치(`quote_index` 방식으로 변경), 공백 발췌 통과, 미해결 요청 덮어쓰기.
