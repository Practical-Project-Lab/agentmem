# agentmem REST API v1.2

기계가 읽는 명세는 `agentmem/openapi.yaml`이에요. 서버는 `agentmem serve`로 띄워요. 이 문서는 설계 의도를 설명해요.

## 1. 검색 단위: 에피소드
- **에피소드** = 실제 사용자 요청 하나 + 다음 요청 전까지 에이전트가 한 모든 일
- ID: `<session_id>#<n>` (예: `ea3890fe-45dd-42fd-95cd-6e6f4b118ec3#1`)
- 에피소드 경계로 보지 않는 것: `isMeta` 메시지, 도구 결과, 합성 메시지(`<command-`, `<local-command`, `<task-notification>`, `<system-reminder>`, `Caveat:`, compaction 뒤 이어가기 요약 — handoff의 `SYNTHETIC_PREFIXES`와 같은 목록), `[Request interrupted ...]`(`turns.interrupts`로 셈), 서브에이전트(sidechain) 메시지. sidechain은 L3에도 넣지 않아요.
- 형식: Claude Code, Codex, omp, pi 세션을 읽어요(`episodes.detect_format`). `source.agent`에 `claude-code` / `codex` / `omp` / `pi`를 적어요. 도구 이름은 에이전트마다 달라요(셸: Claude Code `Bash`, Codex `exec_command`·`shell_command`, omp·pi `bash`).
- **경계 소유권:** 에피소드 경계(어디서 끊는지)는 RAG가 정하고, handoff는 이를 그대로 받아 써요. 두 쪽 경계를 맞추려고 합성 메시지 목록을 handoff 파서와 같게 했어요.
- v0.6 결정 저장소의 결정 중 같은 세션·같은 시간 범위의 것을 `L1.decisions`에 붙여요.

## 2. 엔드포인트

| 메서드 | 경로 | 용도 |
|---|---|---|
| POST | `/v1/search` | 자연어 검색. 카테고리를 자동 지정한 뒤 에피소드를 순위대로 반환 |
| POST | `/v1/answer` | 결정 저장소에서 "X를 어떻게 하기로 했고 왜"에 검증된 답을 반환 (v1.2) |
| GET | `/v1/episodes?project_path=&time_from=&time_to=&agent=&detail=&limit=&cursor=` | 프로젝트·기간의 에피소드를 `time.start` 오름차순으로 전부 나열 (handoff 오프라인 분석용) |
| GET | `/v1/episodes/{id}?detail=L1,L2,L3` | 에피소드 하나를 펼쳐 보기 (L2/L3 나중에 불러오기, L3 페이지 나눔) |
| GET | `/v1/sessions/{id}` | 세션 메타데이터 (agent, compaction 시각, 모델 변경, 에피소드 수) |
| POST | `/v1/classify` | 카테고리만 분류 |
| GET | `/v1/categories` | 고정 카테고리 목록 |

## 3. 입력

```json
POST /v1/search
{
  "query": "monodreams에서 충돌 판정이 이상하게 튀던 버그 어떻게 고쳤는지 가져와줘",
  "category": null,                 // null이면 자동 지정, 값을 주면 그대로 사용(source=user)
  "category_mode": "boost",         // filter | boost | ignore
  "filters": { "project_path": "/Users/.../monodreams", "time_from": "2026-02-01T00:00:00Z",
               "files": ["TransformCollisionDetectionSystem.cs"], "tools": ["mcp__exa__web_search_exa"],
               "agents": ["claude-code"], "episode_ids": null, "exclude_ids": ["…#3"] },   // episode_ids = 이 안에서만 순위, exclude_ids = 이미 본 것 제외
  "detail": ["L1"],                 // 필요한 계층만. 기본값 L1
  "l3_limit": 20, "limit": 5, "cursor": null,
  "as_of": null                     // 특정 시점 기준 조회(그 시각까지 수집된 데이터만)
}
```

- **자동 카테고리는 "찾으려는 과거 작업"의 종류예요.** "가져와줘" 같은 요청 행위 자체를 분류하지 않아요. 이 규칙이 없을 때 위 요청이 `research`로 잘못 분류됐어요.
- 고정 카테고리: `feature` 기능 구현, `bugfix` 버그 수정, `refactor` 리팩터링, `test` 테스트, `config` 설정·환경, `docs` 문서, `research` 조사·분석, `review` 리뷰·PR, `ops` 배포·운영

## 3-1. 결정 답변: `POST /v1/answer` (v1.2)

에피소드 검색은 "그때 무슨 작업을 했나"를 찾고, 이 엔드포인트는 "X를 어떻게 하기로 했고 왜 그랬나"에 답해요. 메인 에이전트가 `NEED_INFO`로 물을 때 쓰는 용도예요.

```json
POST /v1/answer
{
  "query": "create Run → dispatch → 브로커 실패 시 failed 처리 순서가 중복된 건 어떻게 처리하기로 했나?",
  "purpose": "스케줄 dispatch 로직을 고치려 한다",    // 선택. 질문 뒤에 "(작업: …)"으로 붙여요
  "scope": "DataQ",                                   // 결정 scope = 프로젝트 이름. 프로젝트 저장소가 여러 개면 필수. repo_id를 줘도 돼요
  "k": 5,                                             // 답변기에 보여 줄 후보 수
  "caller": "main-agent"                              // 선택. 질문 기록에만 남아요
}
```

- **처리 순서:** 결정 검색(BM25 상위 30 + bge-m3 상위 30을 RRF로 합친 뒤 bge-reranker-v2-m3로 재정렬) → 대체 이력을 따라 현재 결정으로 바꾸고 중복 묶음을 하나로 합치기 → 답변기가 후보에서 최대 3개를 골라 근거 문장 인용 → 인용이 실제 결정문에 있는지 확인 → 검증기가 질문에 직접 답하는지 판정(answer v10).
- **답이 없으면 닫아요:** `status`는 `found`(답 1개) / `multiple`(다른 프로젝트·시기·측면의 답이 여럿) / `not_found` / `partial_only`예요. 뒤의 두 경우 `answer`는 `null`이에요.
- **부분 답은 답이 아니에요:** 질문의 일부만 정하는 결정은 `partial_candidates`에 따로 담아요(`asked`/`gives`에 검증기가 본 차이). SWE-chat 405개 세션 평가에서 이렇게 해서 답 없는 질문에 틀린 답을 내는 경우가 125 → 66으로 줄었어요(`docs/EVAL.md`).
- **답 형식(`Decision`):** 결정문, 결정 시각, `why`(spec §4 줄 `<결정> — <이유>. 기각: <대안>`, 이유·기각 대안의 출처), `chain`(대체 이력, 오래된 것부터), `evidence`(세션, 메시지 번호, 원문 인용, 그 결정이 나온 `episode_id`). 에피소드를 `GET /v1/episodes/{id}?detail=L2,L3`로 펼치면 그때 한 작업을 볼 수 있어요.
- **열린 충돌(`conflicts`):** 같은 질문에 다른 답을 주는데 아직 대체 관계로 정리되지 않은 다른 결정이에요. 예: `[{"with": "D-120", "topic": "E2E 테스트를 무엇부터 할지", "issue": 7, "since": "…"}]`. 없으면 빈 배열이에요. 대체 판정이 나서 정리되면 빠져요. MCP `memory_file`의 결정마다 같은 `conflicts`가 붙어요.
- `candidates[]`에는 답변기가 본 후보와 각 후보의 결과(`selected` / `alternative` / `partial` / `rejected_by_verifier` / `evidence_failed` / `not_selected`)가 있어요.
- LLM 호출은 질문 하나에 2~4번(답변기 1 + 고른 결정마다 검증 1)이에요. CLI 백엔드에서 10~40초 걸려요. `--no-llm`으로 띄운 서버나 `--decisions-db`가 없는 서버에서는 503 `INDEX_UNAVAILABLE`이에요.

## 3-2. 질문 기록

`/v1/search`와 `/v1/answer`를 부를 때마다 한 줄씩 JSONL로 남겨요(기본 `--db`와 같은 폴더의 `query_log.jsonl`, `--log PATH`로 바꾸고 `--no-log`로 꺼요). 시각, `request_id`, `caller`, 질문, `purpose`/`scope`/필터, 결과 ID(답·대안·부분 후보·후보), `trace`, 지연 시간을 적어요. 메인 에이전트가 실제로 묻는 질문을 모아 평가셋으로 쓰려는 용도예요. 레포에는 올리지 않아요(`.gitignore`).

## 4. 출력: 요구 항목 8개와 필드 대응

| 요구 항목 | 필드 | 원천 | LLM 사용 |
|---|---|---|---|
| 1. 프로젝트 폴더 경로 | `episode.project.path`, `repo_id` | transcript에서 가장 많이 나온 `cwd` | 없음 |
| 2. timestamp | `episode.time.start/end` | 메시지 `timestamp` | 없음 |
| 3. 에이전트 출력 L1 | `messages.L1.request/final_reply/steering/summary/decisions` | 사용자 요청 전문 + 마지막 응답(끝 4,000자) + 작업 중 사용자 개입 + Haiku 요약 + v0.6 결정 | 요약만 |
| 3. 에이전트 출력 L2 | `messages.L2[]` (file, language, op, diff, snippet) | Edit/Write의 `structuredPatch`, `newString`, `content` | 없음 |
| 3. 에이전트 출력 L3 | `messages.L3.items[]` (tool, is_mcp, input, result) | `tool_use`/`tool_result` 원문, `mcp__*` 포함 | 없음 |
| (출처) | `episode.source` (agent, model, transcript_path, compactions) | transcript 형식, 가장 많이 쓴 모델, 에피소드 안 compaction 시각 | 없음 |
| 4. 턴 수 | `episode.turns` (user, assistant, tool_calls, interrupts) | 메시지 수 | 없음 |
| 5. 시도 이력 | 6번에 합침 | | |
| 6. 수정 이력 | `episode.modifications[]` | 편집·쓰기(`attempt` = 같은 파일 n번째 수정, `outcome` = applied/error/user_modified) + 빌드·테스트 실행(`kind=check`, passed/failed) + 계획 문서 편집(`plan_edit`) | 없음 |
| 7. 카테고리 | `episode.category`(에피소드), `query.category`(질의) | Haiku, 같은 고정 목록 | 있음 |
| 8. AST | 제공하지 않음 | 대화 중 수정 기준의 위치는 사람의 수정·이후 커밋과 어긋나서 뺐어요. 코드 위치는 L2 diff와 수정 이력의 파일로 확인해요 | |

L1 요약과 카테고리를 빼면 모두 **원본 transcript에서 기계적으로 뽑아요.** LLM이 만든 필드에는 `source: "llm"`을 붙여요.

**L1 요약을 만드는 시점** (`[episodes] summaries`):
- `"lazy"`(기본): `agentmem update`는 요약을 만들지 않아요. 에피소드를 처음 쓸 때 만들어 저장하고, 다음부터는 저장된 것을 써요.
  - `GET /v1/episodes/{id}`(L1 포함)와 문서 팩: 만들 때까지 기다려요. LLM 한 번, 보통 10~30초예요.
  - `/v1/search`: 결과를 요약 없이 바로 돌려주고, 그 페이지에서 요약이 없는 에피소드를 한 번에 묶어 뒤에서 만들어요. 이때 `warnings`에 `SUMMARY_PENDING`이 붙고, 다음 검색부터 요약이 보여요.
  - 대화가 이어져 transcript가 다시 들어와도, 요청과 마지막 응답이 같은 에피소드는 요약을 유지해요. 요약을 만드는 동안 update가 에피소드를 바꿨다면 그 요약은 버려요.
  - `--no-llm` 서버에서는 만들지 않아요. 예산을 넘으면 `BUDGET_EXCEEDED`, 그 밖의 실패는 `SUMMARY_FAILED` 경고로 알리고 요약 없이 응답해요.
- `true`: update 때 모든 에피소드를 요약해요. 예전 동작이고, 9개 세션 기준 LLM 호출의 약 80%가 이 단계였어요.
- `false`: 만들지 않아요.

아직 분류되지 않은 에피소드(카테고리 없음)는 `category_mode: "filter"`로 걸러도 결과에 남아요. 요약을 처음 쓸 때 만들면 대부분의 에피소드가 아직 분류 전이기 때문이에요. dense 임베딩(요청 + 요약)은 다음 index 단계에서 새 요약을 반영해요.

## 5. 상세 수준과 크기
- L1만 받으면 에피소드 하나에 수 KB예요. L2와 L3까지 받으면 수십 KB가 될 수 있어요(예시의 1번 에피소드는 도구 호출 39개).
- `detail` 기본값은 `["L1"]`이에요. 에이전트는 L1으로 먼저 훑고, 필요한 에피소드만 `GET /v1/episodes/{id}`로 L2/L3를 가져와요.
- `L1.request`는 자르지 않아요(`request_truncated`는 항상 false). `L1.final_reply`는 결론이 담긴 **끝** 4,000자를 남기고 잘렸으면 `final_reply_truncated: true`예요.
- L3 `input`은 **객체 모양을 유지해요.** 2,000자를 넘는 문자열 값만 그 자리에서 자르고 잘린 필드 경로를 `input_truncated_fields`에 적어요(예: `["content"]`, `["edits.0.new_string"]`). `result.content`는 2,000자에서 자르고 `result.truncated: true`를 표시해요. 전체가 필요하면 `source.transcript_path`와 `seq`로 원본을 찾아가요.
- `GET /v1/episodes`에서 `l3_limit`을 빼면 도구 호출을 전부 줘요(오프라인 분석용). 검색에서는 기본 20개예요.

## 6. 오류
`{"error": {"code": "...", "message": "...", "retryable": true|false}}`
- `INVALID_ARGUMENT`: 잘못된 입력 (400)
- `NOT_FOUND`: 없는 에피소드 (404)
- `BUDGET_EXCEEDED`: LLM 비용 상한 초과 (429, retryable=false)
- `INDEX_UNAVAILABLE`: 색인을 만드는 중이거나 손상됨 (503, retryable=true)
- `CLASSIFIER_FAILED`: 카테고리 자동 분류 실패. `category_mode=boost`면 카테고리 없이 검색을 계속하고 `query.category: null`과 `warnings[]`에 이 코드를 넣어요. `filter`면 503으로 실패해요(무엇으로 거를지 모르니까요). `category_mode=ignore`면 분류기를 아예 부르지 않아요.
- `INTERNAL`

## 7. MCP 도구
같은 스키마를 MCP 도구로도 열어요(`agentmem mcp` stdio, `POST /mcp` HTTP). `memory_ask`(= `/v1/answer`), `memory_search`(= `/v1/search`), `memory_episode`(= `GET /v1/episodes/{id}`), `memory_file`, `memory_doc_pack`(= `POST /v1/document_pack`, [`DOCUMENT.md`](DOCUMENT.md)), `memory_status`. 사용법은 README의 "MCP로 에이전트에 붙이기"에 있어요.

## 8. 참조 서버 (`server.py`)
표준 라이브러리만으로 돌아가요(`http.server` + SQLite FTS5). torch·sentence-transformers가 있으면 dense 검색이 켜져요. 저장소는 `store.py`가 만들어요.

```bash
agentmem serve                      # agentmem.toml의 [server] host/port, 기본 127.0.0.1:8765
agentmem serve --no-llm             # LLM 끄기: 자동 분류 없음, /v1/answer는 503
agentmem serve --no-dense           # BM25만
python tests/contract_test.py --url http://localhost:8765 [--llm]   # 응답을 openapi.yaml로 검증 (pyyaml, jsonschema 필요)
```

- **검색기:** FTS5 trigram BM25(열 가중치 request 1, final_reply 0.5, summary 1.5, files 2, tools 0.5)에 두 글자 단어 매칭을 더해요. trigram 색인은 세 글자 미만 단어를 못 찾는데, 한국어 단어 대부분이 두 글자라(충돌, 판정) 같은 열에서 `instr`로 따로 찾고 같은 가중치로 점수를 더해요. 카테고리 `boost`는 일치하면 ×1.5, 후보 카테고리면 ×1.2예요.
- **Dense (v1.2):** `pip install "agentmem[dense]"`로 torch와 sentence-transformers를 설치하면 `agentmem/dense.py`가 에피소드(요청 앞 1,500자 + L1 요약)와 결정(`결정 | 인용`)을 bge-m3로 임베딩해요. `/v1/search`는 같은 필터 안에서 dense 상위 50개를 BM25 순위와 RRF(k=60)로 합쳐요. dense로 찾은 결과는 `matched_on`에 `dense`가 붙어요. `retriever: "bm25"`로 끌 수 있어요. 임베딩은 데이터 폴더의 `dense.pt`에 캐시하고 `agentmem update`의 index 단계, 서버 시작 때, 그리고 서버가 떠 있는 동안 저장소가 바뀐 것을 알아챘을 때 새로 들어오거나 바뀐 행만 다시 계산해요(처음 한 번: Apple M 계열 mps에서 결정 4,196개 90초, 에피소드 5,417개 5분 남짓).
- **에피소드 검색 비교(SWE-chat 405개 세션, 한국어 질문, 정답 = 그 결정이 나온 에피소드, 상위 1/5/10개 안에 정답이 든 비율):**

  | | 에이전트 질문 111개 | test410 앞 196개 |
  |---|---|---|
  | BM25 | 23.4 / 40.5 / 47.7 | 14.3 / 29.6 / 35.2 |
  | dense만 | 24.3 / 45.9 / 53.2 | 24.0 / 36.2 / 41.8 |
  | **BM25 + dense (RRF, 기본)** | **28.8 / 50.5 / 58.6** | **27.6 / 41.8 / 45.9** |

  에피소드 본문에 reranker를 붙이는 방식도 해 봤는데, 긴 본문 30개를 재정렬하느라 질문 하나에 수 초~수십 초가 걸려서 뺐어요. 결정 하나를 정확히 찾는 건 에피소드 검색보다 `/v1/answer`가 맞아요.
- **`as_of`:** 에피소드를 저장한 시각(`ingested_at`)보다 이전 데이터만 봐요.
- **결정 연결:** 같은 세션에서 에피소드 시간 범위 안에 나온 결정을 `L1.decisions`에 붙여요.

## 9. 알려진 문제
- **L1 요약에 다른 에피소드 내용이 섞임:** 여러 에피소드를 한 번에 요약하면 뒤 에피소드의 결과가 앞 요약에 들어갔어요. 프롬프트에 "해당 에피소드 블록만 쓴다"는 규칙을 넣어 고쳤어요. 에피소드마다 따로 호출하는 게 더 안전해요.
- **질의와 원문의 언어가 다르면 BM25가 못 찾아요:** 원문이 영어고 질의가 한국어면 BM25로는 거의 못 찾아요. dense(bge-m3)를 켜면 풀려요(8절 표). torch가 없는 환경에서는 BM25만 써요.
- **팀원 메시지가 에피소드로 잡힘:** `<teammate-message …>`로 시작하는 사용자 메시지는 합성 메시지 목록에 없어서 실제 요청으로 세요.
