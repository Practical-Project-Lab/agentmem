# agentmem

코딩 에이전트 대화 기록(Claude Code, omp, pi)에서 **결정**을 뽑아 쌓고, 나중에 다른 에이전트가 "X를 어떻게 하기로 했고 왜 그랬나"를 물으면 근거와 함께 답하는 도구예요.

- 결정마다 원문 인용(verbatim quote)이 붙고, 인용이 대화에 실제로 없으면 버려요.
- 결정이 나중에 바뀌면 대체 관계(`superseded_by`)로 이어서, 답할 때 "이전 결정 → 현재 결정" 이력을 함께 줘요.
- 답은 검증을 거치고, 확신이 없으면 `모름`으로 닫아요. 질문의 일부에만 답하는 결정은 답이 아니라 `partial_candidates`로 따로 줘요.
- 대화를 요청 단위 **에피소드**(요청 → 에이전트가 한 일)로도 쌓아서, 결정의 근거가 된 작업(수정한 파일, 도구 호출)까지 펼쳐 볼 수 있어요.

연구 프로토타입([Practical-Project-Lab/rag_db](https://github.com/Practical-Project-Lab/rag_db))에서 SWE-chat 405개 세션으로 평가한 파이프라인을, 데이터셋에 묶인 부분(레포 목록, 프로젝트 설명, 경로)을 설정 파일로 빼서 정리한 배포판이에요. 평가 결과는 [`docs/EVAL.md`](docs/EVAL.md)에 있어요.

## 라이프사이클

```
transcripts (Claude Code / omp / pi JSONL)
   │  agentmem update  (새로 생기거나 바뀐 transcript만, 몇 번을 다시 돌려도 안전)
   ├─ 1 ingest    세션·메시지 저장, 프로젝트(scope) 지정 ─────────────── 규칙 기반 (LLM 없음)
   ├─ 2 episodes  요청 단위 에피소드 + L1 요약·카테고리 ──────────────── LLM
   ├─ 3 extract   새 메시지에서 결정 추출, 인용 확인, 전역 시간순 ──────── LLM
   ├─ 4 compete   같은 질문에 다른 답을 주는 결정 묶기 → 대체 후보/충돌 ── LLM
   ├─ 5 confirm   대체 후보를 한 쌍씩 판정 (+ 시간 순서) ──────────────── LLM
   ├─ 6 dedup     거의 같은 결정을 한 묶음으로 (bge-m3 + reranker) ────── LLM
   ├─ 7 why       이유·기각 대안을 원문 인용과 함께 보강 ───────────────── LLM
   ├─ 8 files     결정 ↔ 파일 (그 에피소드에서 수정한 파일, 언급) ──────── LLM 없음
   ├─ 9 commits   결정의 편집이 커밋됐나, 지금 코드(HEAD)에 남아 있나 ───── LLM 없음 (git 레포가 있을 때)
   ├─10 docs      레포 문서 중 결정과 같은/다른 말을 하는 절 ──────────── LLM (git 레포가 있을 때)
   ├─11 github    결정 ↔ PR·이슈 (커밋이 들어간 PR, 닫은 이슈, 언급) ───── LLM 없음 (gh CLI)
   └─12 index     결정·에피소드 임베딩 캐시 ─────────────────────────── LLM 없음
         │
         ▼
   agentmem serve  →  POST /v1/answer  (결정 답변: 하이브리드 검색 + 리랭커 → 답변기 → 인용 확인 → 검증기)
                      POST /v1/search  (에피소드 검색: BM25 + bge-m3, RRF)
                      GET  /v1/episodes/{id} …
```

단계별 설명은 [`docs/LIFECYCLE.md`](docs/LIFECYCLE.md), API는 [`docs/API.md`](docs/API.md)와 [`agentmem/openapi.yaml`](agentmem/openapi.yaml)에 있어요.

## 설치

Python 3.11 이상이 필요해요. 기본 기능은 표준 라이브러리만으로 돌아가요.

```bash
git clone <this repo> && cd agentmem
python3.11 -m venv .venv && . .venv/bin/activate
pip install -e .                 # 최소 설치: BM25 검색만
pip install -e ".[dense]"        # 권장: bge-m3 + reranker (하이브리드 검색, 중복 병합). torch 포함
pip install -e ".[api]"          # 선택: Anthropic API 백엔드
scripts/fetch_models.sh          # 선택: 모델 4.5GB를 ./models에 미리 받기 (없으면 첫 실행 때 Hugging Face에서 받아요)
```

LLM은 기본으로 **Claude Code CLI(`claude -p`)** 를 써요. 구독으로 돌아가고, 호출할 때마다 도구를 끄고(`--tools ""`), MCP를 막고, 대화 기록을 남기지 않아요(`--no-session-persistence`). transcript 안의 지시문을 에이전트가 실행해 버리는 일을 막기 위해서예요. API를 쓰려면 `[llm] backend = "api"`와 `ANTHROPIC_API_KEY`를 설정해요.

## 빠른 시작

```bash
agentmem init                     # agentmem.toml 생성
# agentmem.toml을 열어 [[sources]]와 [[projects]]를 채워요 (아래 예시)
agentmem update --plan            # LLM 없이 규모만 확인
agentmem update                   # 한 바퀴 실행 (확인 후 진행, --yes로 생략)
agentmem status
agentmem ask "저장소 DB는 무엇으로 하기로 했고 왜 바꿨어?" --scope todoapp
agentmem serve                    # http://127.0.0.1:8765
```

`agentmem update`는 주기적으로(예: cron, 세션 종료 훅) 다시 돌리면 돼요. 바뀐 transcript의 새 메시지만 처리해요.

### 설정 예시

```toml
[data]
dir = "data"
layout = "per_project"                        # 프로젝트마다 data/<프로젝트>/ 폴더 (기본). "single"이면 data/ 하나에 모두

[[sources]]                                   # Claude Code: 작업 폴더마다 ~/.claude/projects 아래 폴더 하나
path = "~/.claude/projects/-Users-me-work-todoapp"
glob = "*.jsonl"

[[sources]]                                   # omp
path = "~/.omp/agent/sessions"

[[sources]]                                   # pi: /tree·/fork로 버린 가지는 읽지 않아요
path = "~/.pi/agent/sessions"

[[projects]]                                  # 결정 scope. 세션의 작업 폴더로 정해요
name = "todoapp"
description = "할 일 관리 웹앱 (FastAPI + React)"
match = ["~/work/todoapp"]                    # "/"로 시작하면 경로 접두어, 아니면 부분 문자열

[scope]
fallback = "cwd"                              # 어느 프로젝트에도 안 맞으면: 폴더 이름 | "llm"(설명 보고 투표) | "unknown"

[llm]
backend = "cli"
model = "claude-haiku-5-5"
budget_usd = 10.0                             # 한 번 실행에서 이 금액을 넘으면 멈춰요 (다음 실행이 이어서 해요)
```

전체 항목과 기본값은 `agentmem init`이 만드는 파일에 주석으로 있어요.

### Anthropic API로 돌리기

`claude` CLI 없이 API 키로 모든 LLM 단계(추출·판정·보강·답변)를 돌릴 수 있어요. 서버에 올릴 때 이 방식을 써요.

```bash
pip install -e ".[api]"
```

```toml
[llm]
backend = "api"
api_keys_file = "/etc/agentmem/anthropic_keys"   # 한 줄에 키 하나, 위에서부터 사용 (# 주석 가능)
force_model = "claude-haiku-5-5"                 # 모든 단계를 이 모델로 고정 (선택)
effort = "low"                                   # output_config.effort (선택, 없으면 모델 기본값)
budget_usd = 10.0                                # 실행 한 번의 상한
api_cap_usd = 30.0                               # 모든 실행 누적 상한 (data/api_ledger.jsonl)
```

- 키는 `api_keys_file` → `ANTHROPIC_API_KEY` → macOS Keychain `anthropic-api-key` → `ant auth login` 프로필 순서로 찾아요.
- 키가 거부되거나(401/403) 크레딧·사용 한도가 다 되면 그 키를 빼고 다음 키로 넘어가요. 남은 키가 없으면 그 단계가 실패하고, 처리하던 워터마크는 움직이지 않아서 다음 실행이 이어서 해요.
- 429·5xx·연결 오류는 SDK가 다시 시도해요(`max_retries`). 거절(`refusal`)과 잘못된 요청(400)은 다시 시도하지 않아요.
- 비용 기록(`api_ledger.jsonl`)에는 키 대신 `file:2` 같은 이름만 남아요. 환경 변수 `AGENTMEM_BACKEND`, `AGENTMEM_API_KEYS_FILE`, `AGENTMEM_FORCE_MODEL`, `AGENTMEM_BUDGET_USD`, `AGENTMEM_API_CAP_USD`로 설정을 덮어쓸 수 있어요.
- `agentmem llm-check`: 아주 짧은 호출 한 번으로 키·모델·비용 기록을 확인해요.

## 레포와 대조하기 (커밋, 문서, 이슈·PR)

대화 기록만으로는 결정이 실제로 코드에 들어갔는지, 문서와 맞는지 알 수 없어요. 프로젝트에 git 레포를 알려 주면 `update`가 세 가지를 더 해요.

```toml
[[projects]]
name = "myapp"
match = ["~/work/myapp"]
repo = "~/work/myapp"        # 생략하면 match 경로 중 git 레포인 것
github = "owner/myapp"       # 생략하면 origin remote (github.com일 때)
docs = ["docs/**/*.md"]      # 생략하면 모든 *.md / *.mdx
```

| 단계 | 하는 일 | 결정 객체 |
|---|---|---|
| commits | 결정 때 에이전트가 한 편집의 추가된 줄을 찾아, 그 뒤 30일 안에 같은 파일을 바꾼 커밋 중 그 줄을 넣은 커밋을 찾아요. 그리고 지금 HEAD 파일에 그 줄이 남아 있는지 봐요. 파일 이동·이름 변경은 따라가요 | `code.in_head`: yes / partial / no / gone / unknown, `code.files[].landed` |
| docs | HEAD의 문서를 제목 단위 절로 나눠 색인하고, 결정마다 가까운 절 3개까지 LLM이 판정해요. 같은 절은 내용이 바뀔 때만 다시 판정해요 | `docs[]`: agrees / contradicts + 근거 |
| github | `gh` CLI로 이슈·PR을 받아(바뀐 것만), 편집이 들어간 커밋의 PR, 그 PR이 닫은 이슈("Fixes #N"), 결정 근처 대화에 나온 번호를 이어요 | `links[]`: pr / closes / mentioned |

- 사람이 나중에 손으로 되돌린 결정은 `in_head: "no"`가 돼요. 문서가 갱신되지 않은 결정은 `docs`의 `contradicts`로 드러나요.
- 레포 경로는 transcript의 절대 경로와 달라도 돼요. 경로 끝부분이 맞는 파일로 이어요.
- 비용: commits·github는 LLM이 없어요. docs는 후보 절이 있는 결정 8개마다 호출 1번이에요. SWE-chat monodreams(결정 600개, 문서 106개)에서 후보 22개, 호출 3번이었어요.
- 레포가 없는 프로젝트는 세 단계를 건너뛰어요. `gh`가 없거나 로그인하지 않았으면 github 단계만 건너뛰어요.

## MCP로 에이전트에 붙이기

에이전트(pi 플러그인, Claude Code, 다른 MCP 클라이언트)가 작업하면서 결정 기억을 도구로 불러 쓸 수 있어요. 도구는 모두 읽기 전용이에요.

| 도구 | 하는 일 |
|---|---|
| `memory_ask` | X를 어떻게 하기로 했고 왜 그랬나 (`/v1/answer`와 같음, LLM 사용) |
| `memory_search` | 과거 에피소드 검색 (BM25 + bge-m3) |
| `memory_episode` | 에피소드 하나 펼쳐 보기 (L1 요약, L2 코드, L3 도구 호출) |
| `memory_file` | 파일에 연결된 현재 결정 (수정 전에 확인) |
| `memory_doc_pack` | 인수인계 문서용 T3 절별 자료 (아래 "인수인계 문서") |
| `memory_status` | 프로젝트별 결정 수, 마지막 갱신 |

두 가지 방식으로 붙일 수 있어요.

```bash
# 1) stdio: 클라이언트가 하위 프로세스로 띄워요 (로컬)
claude mcp add agentmem -- agentmem -c /path/to/agentmem.toml mcp
# 2) HTTP: agentmem serve가 REST와 함께 POST /mcp도 받아요 (서버)
agentmem serve --port 8765        # → http://127.0.0.1:8765/mcp
```

- 프로토콜은 팀 rag_db 하네스 MCP(`api/HARNESS.md`)와 같은 규칙이에요: MCP `2026-07-28` stateless, `server/discover`·`tools/list`·`tools/call`, `params._meta`에 버전. 그래서 pi 플러그인이 두 서버를 같은 방식으로 부를 수 있어요.
- `initialize`로 시작하는 예전 클라이언트(2025-06-18, 2025-11-25)도 받아요.
- 결과는 `structuredContent`에 담고, 같은 JSON을 `content[0].text`에도 넣어요. 인자가 잘못되면 `isError: true`예요.
- stdio 모드에서는 로그를 stderr로만 보내요. stdout에는 JSON-RPC만 나가요.

## 인수인계 문서 (팀 템플릿 T3)

기능 하나를 새 담당자에게 넘길 때, 팀이 고른 **T3 적응형 혼합형** 템플릿의 절마다 과거 세션 자료를 출처와 함께 묶어 줘요(문서 팩). 문서를 직접 쓰게 할 수도 있어요.

```bash
agentmem doc "충돌 감지·해결" --purpose "새 담당자가 변경 내용과 남은 문제를 파악하도록" --scope monodreams
agentmem doc "충돌 감지·해결" --purpose "..." --generate --source src/a.cs --out doc.md     # IR 조건 문서
```

REST `POST /v1/document_pack`, MCP `memory_doc_pack`, `/v1/answer`의 `want.template: "doc_t3"`로도 받을 수 있어요. 요청·응답과 팀 실험(I0 / I2 / IR) 대응은 [`docs/DOCUMENT.md`](docs/DOCUMENT.md)에 있어요.

## 비용과 시간 (참고)

| 데이터 | 처리 | CLI 환산 비용 | 시간 |
|---|---|---|---|
| 합성 픽스처 3개 세션 | 전체 9단계 | 약 $0.01 | 약 2.5분 |
| SWE-chat 405개 세션 (연구 프로토타입) | 결정 4,196개 추출·판정·보강 | 약 $15 (API) + CLI | 수 시간 |
| 질문 1개 (`/v1/answer`) | 검색 + LLM 2~4번 | 약 $0.002 | 약 13초 (CLI) |
| 인수인계 문서 1개 (`agentmem doc --generate`) | 결정 분류 + 문서 생성 | 약 $0.009 (Haiku) | 측정 안 함 |

## 데이터와 보안

- 모든 데이터는 `[data] dir`(기본 `./data`)에만 저장돼요. 기본(`layout = "per_project"`)은 프로젝트마다 폴더를 따로 둬요.
  ```
  data/
    routes.json            세션(transcript) → 프로젝트. 한 번 정하면 바뀌지 않아요
    llm_calls.jsonl  api_ledger.jsonl  query_log.jsonl      (모든 프로젝트 공용)
    todoapp/               decisions.db  episodes.db  dense.pt
    team__notes/           (프로젝트 이름의 / 는 __ 로)
  ```
- 프로젝트마다 저장소가 따로라서, 결정의 대체·중복·경합 판정은 같은 프로젝트 안에서만 해요. 프로젝트 하나를 지우거나 다른 사람에게 넘길 때는 그 폴더만 다루면 돼요.
- 예전처럼 `data/`에 저장소 하나가 있으면 `agentmem split`이 프로젝트별 폴더로 나눠요(LLM 없음, 원본은 `data/_single_backup/`에 남겨요). 프로젝트 사이의 관계·경합은 이때 빠져요.
- 서버(`agentmem serve`, `agentmem mcp`)는 모든 프로젝트를 한 번에 열어요. 프로젝트가 여러 개면 요청에 `scope`(프로젝트 이름)를 줘야 해요. 에피소드·세션을 ID로 열 때는 필요 없어요.
- 메시지는 저장 전에 API 키·토큰·비밀번호·개인 키 패턴을 가려요(`transcripts.SECRET`). 완벽하지 않으니 데이터 폴더는 원본 transcript와 같은 수준으로 다뤄 주세요.
- 서버는 기본으로 `127.0.0.1`에만 열려요. 에피소드에는 도구 입력·출력 원문이 들어 있어요.
- LLM으로 보내는 건 transcript 내용이에요. 외부로 보내면 안 되는 대화가 있는 폴더는 `[[sources]]`에서 빼거나 `exclude`로 거르세요.

## 테스트

```bash
python -m unittest discover -s tests          # 오프라인: LLM·모델 없이 (스크립트 응답), 1초 미만
python tests/make_fixtures.py                 # 합성 픽스처 다시 만들기
python tests/contract_test.py --url http://localhost:8765   # 실행 중인 서버의 응답을 openapi.yaml로 검증
```

## 개발

`dev`에서 `feature/<이름>` 브랜치를 만들어 작업하고 PR로 `dev`에 병합해요. `dev`가 바뀌면 CI가 테스트 후 `release`로 자동 병합해요. 자세한 건 [`CONTRIBUTING.md`](CONTRIBUTING.md)에 있어요.

## 알려진 한계

- 프롬프트가 한국어라 결정·요약이 한국어로 저장돼요. 질문은 한국어·영어 모두 되지만(bge-m3), 다른 언어로 저장하려면 프롬프트를 바꿔야 해요.
- 평가는 SWE-chat(영어 대화, 4개 레포)과 LLM이 만든 질문으로 했어요. 실제 사용 질문으로는 아직 평가하지 않았어요. `query_log.jsonl`에 쌓이는 질문으로 다시 평가하는 게 다음 단계예요.
- transcript는 뒤에 덧붙기만 한다고 가정해요(append-only). 중간이 바뀐 파일은 새 메시지만 반영돼요.
- 커밋 대조는 결정이 나온 요청(에피소드) 안의 편집만 봐요. 다음 요청에서 이어서 고친 파일은 그 결정에 붙지 않아요. 에이전트가 고친 줄을 사람이 다듬어 커밋했으면 못 찾을 수 있어요(`landed: null`).
- 문서 대조는 LLM 판정이라 틀릴 수 있어요. `contradicts`는 확인할 곳을 알려 주는 신호로 쓰세요.
