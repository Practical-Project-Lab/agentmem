# 라이프사이클 상세

`agentmem update` 한 번이 아래 9단계를 순서대로 돌아요. 실행마다 `runs` 테이블에 단계별 통계·시간·비용이 남아요(`agentmem status`). 어느 단계에서 멈춰도(예산 초과, 사용량 한도, 중단) 다음 실행이 이어서 해요. 특정 단계만 돌리려면 `agentmem update --only extract,why`처럼 써요.

| 단계 | 입력 → 출력 | 다시 돌려도 안전한 이유 |
|---|---|---|
| 1 ingest | transcript → `sessions`, `messages` | 파일 해시가 같으면 건너뜀. 메시지는 이미 있는 개수 뒤만 추가 |
| 2 episodes | transcript → `episodes.db` | 파일 해시가 바뀐 세션만 통째로 다시 만듦 |
| 3 extract | 워터마크 뒤 메시지 → `decisions` | 세션별 `extracted_upto`. 창(window)이 성공해야 워터마크가 움직임 |
| 4 compete | 이번 실행의 새 결정이 든 묶음 → 대체 후보 `links`, 충돌 `issues` | 새 결정이 없는 묶음은 보내지 않음 |
| 5 confirm | 대기 중인 대체 후보 → `status=superseded` | 판정한 링크는 `pending`에서 빠짐 |
| 6 dedup | 같은 scope의 가까운 결정 쌍 → `dup_of` | 판정한 쌍은 `dedup_judged`에 남아 다시 묻지 않음 |
| 7 why | 이유·대안이 빈 결정 → `why_backfill` | 한 번 처리한 결정은 건너뜀. 100개마다 커밋 |
| 8 files | 결정 + 에피소드 수정 기록 → `decision_files` | 매번 새로 만듦(LLM 없음) |
| 9 index | 결정·에피소드 텍스트 → `dense.pt` | 텍스트 해시가 바뀐 행만 다시 임베딩 |

## 1. ingest: 세션과 프로젝트
- transcript 형식은 자동으로 알아내요: Claude Code(`type: user|assistant`), omp(`type: message`, `session`, `compaction`, `model_change`), pi(omp와 같은 항목의 `id`/`parentId` 트리), Codex(`{timestamp, type, payload}` 줄: `session_meta`, `response_item`, `event_msg`). Codex는 사용자가 친 메시지(`event_msg user_message`, 최신 형식은 `item_completed`의 `UserMessage`)만 요청으로 보고, AGENTS.md·환경 정보처럼 끼워 넣는 메시지와 Codex가 스스로 띄운 서브에이전트 세션은 빼요.
- 결정 추출에 쓰는 메시지는 사람이 읽는 텍스트만이에요. 도구 호출·결과, `isMeta`, 사이드체인, compaction 요약, 하네스가 넣은 메시지(`<command-`, `<task-notification>` 등)는 빼고, `<system-reminder>`는 지워요. 2만 자가 넘는 메시지는 앞 2천 자만 써요.
- 저장 전에 비밀값 패턴(API 키, GitHub·HF 토큰, AWS 키, 개인 키, `password=`, `--password 값`, Bearer 토큰, URL 속 비밀번호 등)을 가려요. 구조화된 도구 입력은 필드 이름(password, token, secret, api_key …)으로도 가려요. `password: 값`처럼 `:`/`=` 뒤의 값은 줄 끝까지 가려요(공백이 든 비밀번호를 반만 가리지 않도록). 규칙이 바뀌면(`agentmem/mask.py`의 `MASK_VERSION`) 저장소를 열 때 이미 저장된 행을 다시 가려요. 원본 transcript가 있으면 마스킹 전 원문과 맞춰 봐요(`realign`): 자리표시(`[MASKED]`) 밖이 같으면 같은 메시지로 보고 새 규칙으로 다시 가리고, 예전 규칙이 남긴 비밀값 조각은 결정·요약에서도 지워요. 그래서 마스킹 규칙이 바뀐 것을 대화가 바뀐 것으로 착각해 되감기(rewind)하거나 결정을 abandoned로 바꾸지 않아요. ingest도 같은 비교를 해서, 저장소를 다시 열기 전에 transcript가 늘어난 경우도 같아요.
- **scope(프로젝트)** 는 세션의 작업 폴더(`cwd`)로 정해요. `[[projects]]`의 `match` 순서대로 맞춰 보고, 없으면 `scope.fallback`을 따라요. 한 번 정한 세션의 scope는 바뀌지 않아요.
- 기본 레이아웃(`[data] layout = "per_project"`)에서는 이 판정을 단계 1보다 먼저 해서 transcript를 프로젝트로 나누고(`data/routes.json`), 아홉 단계를 프로젝트마다 `data/<프로젝트>/` 저장소에서 따로 돌려요. 그래서 아래 단계의 비교(추출 때 보는 활성 결정, compete, dedup)는 모두 한 프로젝트 안에서만 일어나요.
  - 연구 프로토타입은 창(window)마다 LLM이 프로젝트를 골랐어요. 실제 사용에서는 작업 폴더가 거의 항상 프로젝트를 알려 줘서 규칙으로 바꿨어요. 작업 폴더가 없거나 섞여 있으면 `fallback = "llm"`을 쓰면 돼요(세션당 1번 호출).

## 3. extract: 결정 추출
- 세션별로 워터마크 뒤 메시지를 최대 4만 5천 자 창으로 자르고(앞 6개 메시지는 맥락으로 같이 보여 줌), **모든 세션의 창을 시간순으로** 처리해요. 세션마다 따로 처리하면 나중 세션의 결정이 먼저 들어가 대체 방향이 뒤집혀요.
- LLM은 창마다 최근 활성 결정 120개(모든 scope)를 보고 각 결정을 `new` / `supersedes:<ID>` / `duplicate:<ID>`로 표시해요.
- 결정마다 근거 메시지에서 **그대로 복사한** 20~150자 인용이 있어야 해요. 인용이 그 메시지(또는 창의 다른 새 메시지)에 없으면 버리고 `ops_log`에 `quote_rejected`로 남겨요.
- `supersedes`로 표시된 결정은 `pending`으로 들어가고, 5단계에서 확정돼요. 없는 ID를 가리키면 `new`로 바꿔요.

## 4~5. compete / confirm: 대체 관계
- 추출 단계는 최근 120개만 보기 때문에 오래된 결정을 바꾸는 경우를 놓쳐요. compete는 scope별 활성 결정 전체에서 "같은 질문에 다른 답"인 묶음을 찾아요. 150개가 넘는 scope는 bge-m3 k-means로 주제별로 나눠요(dense가 없으면 시간순으로 150개씩).
- 묶음의 시간 순서는 LLM이 아니라 `decided_at`으로 정해요. `replace`/`duplicate`는 가장 새 결정 → 나머지로 대체 후보를 만들고, `conflict`(둘 다 유효해 보이는데 양립 불가)는 사람이 볼 `issues`로 남겨요.
- confirm은 대체 후보를 한 쌍씩 판정하고, 새 결정이 실제로 더 나중이어야 확정해요. 확정되면 이전 결정은 `superseded`, `superseded_by`가 채워지고, 대체된 결정이 든 충돌 이슈는 자동으로 닫혀요.

## 6. dedup: 거의 같은 결정
- 다른 세션에서 같은 결정을 다시 말하는 일이 많아요. SWE-chat 405개 세션에서는 결정 4,196개 중 341개가 109개 묶음으로 합쳐졌어요(후보 쌍 1,745개 중 333쌍 병합). 같은 scope의 활성 결정끼리 결정 문장만으로 bge-m3 코사인 0.70 이상 상위 5개 이웃을 후보로 하고, LLM이 양방향 함의를 판정해요. 서로 함의하면 같은 결정이에요. 한쪽만 함의해도 cross-encoder 점수가 0.95 이상이면 합쳐요.
- 지우지 않고 `dup_of`(결정 → 대표 결정)만 만들어요. 검색은 묶음에서 하나만 보여 주고, 평가는 묶음을 한 답으로 쳐요.

## 7. why: 이유와 기각 대안
- 추출 때 이유나 대안이 비어 있던 결정에 대해, 결정 메시지 앞 8개·뒤 4개를 보고 이유와 "검토했지만 채택하지 않은 대안"을 찾아요. 각 항목은 대화 원문 인용이 있어야 남아요.
- 답변의 spec §4 줄은 `<결정> — <이유>. 기각: <대안>. 이전 결정(나중에 바뀜): <대체된 결정>` 형식이에요.

## 8. files: 결정과 파일
- 결정이 나온 에피소드에서 결정 이후에 실제로 수정한 파일(`edit_after`), 그 에피소드에서 수정한 파일 전체(`edit_episode`), 결정문·인용·주변 메시지에 나온 파일 이름을 연결해요. `answer.by_file()`이 이걸 써요.

## 답변 (`/v1/answer`, `agentmem ask`)
1. BM25 상위 30 + bge-m3 상위 30을 RRF로 합치고 bge-reranker-v2-m3로 상위 10개를 골라요(dense가 없으면 BM25만).
2. 대체 이력을 따라 현재 결정으로 바꾸고 중복 묶음을 하나로 합쳐 상위 k개(기본 5)를 남겨요. scope를 주면 그 프로젝트 것만 남겨요.
3. 답변기(LLM)가 후보에서 최대 3개를 고르고 근거 문장을 복사해요. 복사한 문장이 결정문(또는 이유)에 실제로 없으면 버려요.
4. 검증기(LLM)가 고른 결정마다 "질문이 묻는 바로 그 항목을 정하는가"를 판정해요. 일부만 정하면(`partial`) 답이 아니라 `partial_candidates`로 가요.
5. 남은 결정 중 검색 순위가 가장 높은 것이 답이고, 나머지는 `alternatives`예요. 하나도 없으면 `모름`이에요.

## 연구 프로토타입에서 일부러 뺀 것
- **요약 트리**(세션 → 레포 → 프로젝트 요약, 근거 결정 ID 인용): 어떤 답변 경로도 쓰지 않았고, 결정이 바뀔 때마다 다시 요약하지 않으면 대체된 결정을 인용한 낡은 요약이 남았어요. 개요가 필요하면 그 순간의 유효 결정을 scope로 걸러 요약하는 쪽이 낡지 않아요. rag_db에서도 v1.3에서 뺐어요.
- **AST 위치**(바뀐 코드를 감싸는 함수·클래스): 대화 중 수정 직후의 코드 기준이라 사람이 고친 코드와 이후 커밋을 반영하지 못했어요. 코드는 L2 diff와 수정 이력(파일·시도·결과)으로만 남겨요.
