# QMD 모델 파일을 재사용하는 로컬 추론

## 역할
QMD의 검색 명령이나 내부 함수를 호출하지 않는다. 이미 내려받은 GGUF만 읽고 별도 llama.cpp HTTP 서버로 실행한다. PostgreSQL은 문서와 검색 인덱스를 소유하며 Gemini는 검색된 근거로 답변을 만든다.

| 역할 | 파일 | SHA-256 |
| --- | --- | --- |
| 문서·질문 임베딩 | `~/.cache/qmd/models/hf_ggml-org_embeddinggemma-300M-Q8_0.gguf` | `f470220f84b6235197541352d22f10bf00098a8242c18eaacea9c8a4add557bc` |
| 후보 재평가 | `~/.cache/qmd/models/hf_ggml-org_qwen3-reranker-0.6b-q8_0.gguf` | `22c9979ce4fbcdc5acdc310c6641c32797eff1aa980b8f7a2db8a8ea23429a48` |

검증한 runtime은 Homebrew `llama.cpp 0.9.0`, build `12110`, commit `cd959bae9`다. 최초 설치는 `brew install llama.cpp`이며 다른 버전에서는 `probe`로 다시 확인한다. 기존 모델을 다시 다운로드하거나 QMD의 SQLite·collection·설정을 변경하지 않는다. 모델 파일이 없거나 hash가 다르면 시작을 거절한다. 새로운 모델을 쓰려면 fingerprint와 차원·prefix·평가 결과를 바꾸고 문서를 다시 임베딩해야 한다.

## 실행
프로젝트 루트에서 실행한다.

```bash
scripts/local-models.sh start
scripts/local-models.sh status
scripts/local-models.sh probe
scripts/local-models.sh stop
```

시작 명령은 background 프로세스를 생성하고 바로 반환한다. 모델 로딩이 끝난 뒤 `probe`가 성공해야 수집과 API를 실행한다. PID와 시작 시각·실행 명령이 일치하는 프로세스만 종료하며 다른 프로그램이 포트를 사용하면 임의로 종료하지 않는다. 로그는 `.runtime/local-models/embedding.log`와 `reranking.log`다. `scripts/local-models.sh --check`는 파일 hash와 실제 추론을 함께 검증한다.

기본은 loopback `127.0.0.1:8091`과 `:8092`다. Docker API가 macOS 모델 서버에 연결하려면 `.env`에 충분히 긴 임의의 `LOCAL_MODEL_API_KEY`를 설정하고 다음처럼 실행한다. 값을 대화나 로그에 출력하지 않는다.

```bash
scripts/local-models.sh stop
scripts/local-models.sh start --host 0.0.0.0
scripts/local-models.sh probe
```

`0.0.0.0`은 LAN에서도 연결될 수 있으므로 신뢰할 수 있는 로컬 개발망에서만 사용한다. 비-loopback 실행은 키가 없으면 거절한다. API 키는 권한 0600 파일로 서버에 전달하므로 process 인자에는 나타나지 않는다. CORS는 localhost로 제한하고 웹 UI는 끈다. 컨테이너는 `EMBEDDING_URL=http://host.docker.internal:8091`, `RERANKING_URL=http://host.docker.internal:8092`와 같은 키를 사용한다. 키를 바꿀 때는 반드시 서버를 stop한 뒤 start한다. host 프로세스는 Gemini/API 인증 비밀값을 전달받지 않는다.

## 읽을 코드와 계약
`src/economy_flow_rag/inference.py`가 전체 adapter다.

1. 문서는 `title: none | text: {content}`, 질문은 `task: search result | query: {query}`로 변환한다. 입력 목적에 맞는 서로 다른 prefix를 적용하되 모델과 공간은 같다.
2. `/v1/embeddings`의 차원 768·응답 개수·index·유한값·0이 아닌 norm을 확인하고 L2 정규화한다. 최대 16개씩, 문서당 4,000자, 질문당 2,000자로 제한한다. 모델의 token context가 먼저 초과되면 조용히 자르지 않고 오류로 처리한다.
3. `/reranking`은 최대 20개 후보를 받아 원래 후보 index와 relevance score를 돌려준다. 중복·범위 밖 index와 잘못된 score를 거절한다. 높은 순으로 정렬하며 score를 정답 확률로 해석하지 않는다.
4. 모델 alias는 GGUF hash의 앞부분과 처리 버전을 포함한다. 시작 스크립트가 전체 hash를 검증하며 adapter는 서버 응답 alias를 검사한다. 수집 기록의 fingerprint가 현재 adapter와 다르면 검색에서 제외해야 한다.
5. 네트워크·timeout·429·일시적 5xx에만 최대 두 번 재시도한다. 인증 실패와 잘못된 JSON·벡터는 재시도하지 않는다. timeout은 `InferenceTimeout`, 나머지는 `InferenceError`로 API 경계에 전달한다.

## 실제 관측
검증 환경의 두 파일을 실제로 로드했다. query 1개와 한국어 문서 2개에서 모두 768차원, 정규화 norm 1을 관측했다. 삼성전자 DRAM 가격 상승 문장이 점심 메뉴 문장보다 높게 재평가되었다. 별도 초기 smoke의 score는 관련 문장 `0.999705`, 무관 문장 `0.0000085`였다. 이는 endpoint·파일 호환성의 확인이며 수집 자료 전반의 검색 품질을 입증하지 않는다. 품질은 별도 평가 질문으로 측정한다.

HTTP 대체 응답 테스트는 `uv run pytest tests/test_inference.py -q`, 실제 파일 검증은 `scripts/local-models.sh probe`다. 후자는 Gemini API를 호출하지 않는다.

## 공식 참고
- [llama.cpp server: embeddings와 reranking endpoint](https://github.com/ggml-org/llama.cpp/tree/master/tools/server)
- [Google EmbeddingGemma: retrieval query/document prefix](https://ai.google.dev/gemma/docs/embeddinggemma/inference-embeddinggemma-with-sentence-transformers)
- [QMD: 로컬 GGUF 기반 검색 구조](https://github.com/tobi/qmd)
