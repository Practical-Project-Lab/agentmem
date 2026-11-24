# pi에서 쓰기: 처음 구축과 자동 갱신

[pi](https://github.com/badlogic/pi-mono) 세션(`~/.pi/agent/sessions`)으로 결정 기억을 만들고, pi를 쓰는 동안 저절로 갱신되게 하는 방법이에요.

```
pi 세션 파일 ──(지시가 끝나고 5분 조용하면 / pi 종료 시)──▶ agentmem update --if-idle ──▶ ~/.agentmem/data/<프로젝트>/
                         agentmem/integrations/agentmem-update.ts             (백그라운드, 한 번에 하나만)
```

## 1. 처음 구축

```bash
pip install "agentmem[api]"               # 또는 레포 클론 후 pip install -e .
agentmem init --agent pi                  # ~/.agentmem/agentmem.toml 생성
agentmem update --plan                    # 처리할 양만 확인 (LLM 안 씀)
agentmem update                           # 첫 구축 (확인 후 진행)
```

- `init --agent pi`는 지금까지의 pi 세션을 훑어 작업 폴더를 모으고, **git 레포 단위로 `[[projects]]`를 하나씩** 만들어요. 같은 레포의 하위 폴더에서 연 세션도 한 프로젝트로 묶여요.
  ```
  wrote ~/.agentmem/agentmem.toml: source ~/.pi/agent/sessions, 2 projects
    gir                      /Users/me/work/gir  (12 sessions)
    notes                    /Users/me/notes     (3 sessions)
  ```
- 나중에 생긴 레포는 설정에 없어도 폴더 이름으로 프로젝트가 정해져요(`scope.fallback = "cwd"`).
- `agentmem init --agent pi --build --extension`은 설정, 확장 설치, 첫 구축을 한 번에 해요.
- 설정 파일을 따로 주지 않으면 `./agentmem.toml`, 없으면 `~/.agentmem/agentmem.toml`을 써요(`$AGENTMEM_CONFIG`가 우선).

## 2. 자동 갱신 (pi 확장)

```bash
agentmem init --agent pi --extension      # 설정 + 확장 설치 (~/.pi/agent/extensions/agentmem-update.ts), pi 재시작
```
이미 설정이 있으면 확장 파일만 복사해도 돼요: `cp agentmem/integrations/agentmem-update.ts ~/.pi/agent/extensions/`. 확장은 pip 패키지에 들어 있어요.

| 언제 | 동작 |
|---|---|
| 지시 하나가 끝나고(`agent_end`) `AGENTMEM_IDLE_S`(기본 300초) 동안 새 지시가 없을 때 | `agentmem update --if-idle`를 백그라운드로 실행 |
| pi를 끄거나 세션을 바꿀 때(`session_shutdown`) | 아직 반영 안 된 지시가 있으면 바로 실행 |
| `/memory update` | 지금 바로 실행 |
| `/memory status` | 프로젝트별 유효한 결정 수, 자동 갱신 설정 |

- 갱신은 pi와 분리된 프로세스로 돌아서 pi가 기다리지 않고, pi를 꺼도 끝까지 돌아요. 출력은 `~/.agentmem/update.log`.
- 데이터 폴더마다 갱신은 하나만 돌아요(`data/.update.lock`). 돌고 있는 중에 또 부르면 표시만 남기고(`data/.update.pending`) 끝나고, 돌던 갱신이 한 번 더 돌아 그 사이 바뀐 대화까지 넣어요.
- 대화가 계속 이어지면 다음 갱신 때 새 턴만 들어가요(바뀐 파일만, 중복 없음).

| 환경 변수 | 기본값 | 뜻 |
|---|---|---|
| `AGENTMEM_BIN` | `agentmem` | agentmem 명령 경로 (가상환경이면 그 안의 경로) |
| `AGENTMEM_CONFIG` | `~/.agentmem/agentmem.toml` | 설정 파일 |
| `AGENTMEM_IDLE_S` | `300` | 마지막 지시 뒤 기다리는 초. `0`이면 지시마다 |
| `AGENTMEM_AUTO` | (켜짐) | `0`이면 자동 갱신 끔 (`/memory`는 동작) |

## 3. 확장 없이

```bash
agentmem watch --interval 300             # 세션 파일이 바뀌면 갱신 (터미널에 띄워 두기)
*/10 * * * * agentmem update --if-idle    # 또는 cron
```

## 비용

갱신마다 새 대화의 결정 추출·판정에 LLM을 써요(`[llm] backend`, 실행당 `budget_usd`). 지시가 끝날 때마다가 아니라 조용해진 뒤 한 번 돌게 한 이유예요. LLM 없이 기록만 쌓으려면 cron에 `agentmem update --only ingest,episodes,files --yes`를 쓰고, `[episodes] summaries = false`로 두세요(기본값 `"lazy"`는 update 때 요약을 만들지 않고, 에피소드를 처음 볼 때 만들어요).
