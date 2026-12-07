# 검사 회차와 상태 기계(FSM)

- 갱신: 2026-12-04 (현재 위저드 흐름, v2 동결 트리거, v3 진입 확인 추가)
- 관련: [CODE_STATUS.md](CODE_STATUS.md)(모듈별 상태), [DECISIONS.md](../DECISIONS.md) DEC-007·008·012·013, [UI_SCREEN.md](UI_SCREEN.md), [COMM_PROTOCOL.md](COMM_PROTOCOL.md)

## 사용자 확인 기반 검사 회차 (DEC-013)

현장 설정 `config/field/hub_c.yaml`은 위저드를 켠다. 단계도·예외·테스트는 [SCENARIOS.md](SCENARIOS.md) §1~4, 버튼과 SSE는 [UI_SCREEN.md](UI_SCREEN.md)와 [COMM_PROTOCOL.md §9](COMM_PROTOCOL.md#9-dec-013-검사-회차-통신)를 본다.

| 상태 | 구간 | 구현 기준 |
|---|---|---|
| 구현됨 | 시작·분석 (2026-12-04 흐름) | 대기 화면(STANDBY) 터치 1 → 인사 화면(WELCOME, 노드 기동) → 터치 2 → `ANALYZING`. `hub/wizard.py`의 `WizardFSM.handle()`·`_start_inspection()`이 터치 2, Q1 "하차했습니다", 확인 불가의 "다시 확인"에서 이전 결과를 비우고 새 `confirm_id`를 발급한다 |
| 구현됨 | 분석 1회 (3초) | `Inspection.step()`은 A·B·RGB의 현재 번호에 해당하는 `Report.confirm` 응답을 저장한다. 결과는 **시작부터 `analysis_s`(3초)가 지난 뒤에만** 낸다(2026-12-05: 사람을 처음 봐도 3초 분석을 다 돌린 뒤 알림). 그때 `occupied`가 하나라도 있으면(3초 안에 한 번이라도 봄) 사람 감지, 모두 `empty`면 통과다. 한 대라도 `empty`이고 나머지가 `fault`이거나 제한 시간까지 무응답이면 그 카메라를 빼고 통과(`confirmed_without_<노드>`, 2026-12-05), `empty`가 하나도 없으면 `wizard.unknown_as_safe`(기본 true, 2026-12-05)에 따라 통과(`confirmed_without_<노드들>`), false면 확인 불가다. 분석(새 번호)은 ANALYZING 진입 `light_settle_s`(0.5초) 뒤 시작한다(조명 안정). 저장한 `empty`는 그 노드가 무응답이 되거나 재부팅하거나 `pending`으로 돌아가면 버린다. 제한을 넘긴 뒤에는 새 `empty`를 받지 않고, 답이 부족하면 확인 불가다 |
| 구현됨 | 경고·관리자 호출 | `WizardFSM._finish_inspection()`은 사람 감지만 실패로 센다(확인 불가는 세지 않고 `WARN_UNKNOWN`, 2026-12-05). 1차 감지는 `WARNING` → (3초) `Q1` "사람이 전부 하차했나요?", 1차 확인 불가는 `WARN_UNKNOWN`. 합산 `max_retries`(현장 2)회째면 `ALERT` → (5초) `MANAGER` → (5초) 대기. 관리자 호출은 시연용이다(알림·기록 없음, C 로그에도 `ALERT`·`MANAGER`·SOS 입력을 남기지 않는다) |
| 구현됨 | 통과·입고·허가 | `SAFE`(3초) → `INBOUND` 차량 번호 입력. 형식이 맞는 번호를 받으면 입고 진행 안내(`reason` `inbound_go`) 동안만 허가하고, 3초 뒤 대기 화면이다 |
| 구현됨 | 무조작·SOS | WELCOME · Q1 · WARN_UNKNOWN 무조작 30초, INBOUND 60초 → 대기 화면. 화면 위 SOS는 대기 화면을 뺀 어느 단계에서든 `ALERT`. `admin_reset`은 어디서든 대기 화면. 미완료 세션 잠금(`lock_unclosed`)은 이 흐름에서 뺐다 |
| 범위 밖(팀 결정) | 통과 뒤 재진입 감지 | `SAFE`·`INBOUND` 도중에는 노드 상태가 달라져도 분석 결과를 유지한다(DEC-013) |
| 구현됨 | 통과 전 관문 (`pass_gate`) | 확장 훅. 기본 None. 모든 노드가 `empty`여도 훅이 사유를 돌려주면 `WARN_UNKNOWN`(그 사유)이다. 실패 횟수·관리자 호출은 기존 규칙 그대로. v3 진입 확인이 쓴다(아래 "v3 진입 확인") |
| 구현됨 | 탐지 근거 사진 | 노드의 `node/evidence.py`가 분석 답이 `occupied`가 된 프레임의 감지 박스만 잘라 C에 HTTP로 올린다. C의 `hub/evidence.py`가 `WizardFSM.evidence_id`의 사진만 메모리에 두고, `WARNING`·`Q1`·`ALERT` 화면에 표시한다(호출 완료 `MANAGER`에는 없음). 판정에는 쓰지 않는다(SCENARIOS E12·E14) |
| 구현됨(장치 연동 전) | 조명 (ESP32) | `WizardFSM.light_on`: ANALYZING · WARNING · Q1 · WARN_UNKNOWN · ALERT에서 켬. Hub가 값이 바뀔 때 `hub/light.py`의 장치에 보낸다. ESP32 HTTP 규격은 구현 예정이라 지금은 `NoLight`(아무것도 안 함) |
| 구현 전 | 차량 내부 가시성 | 전체 화면 밝기는 `node/health.py`에서 검사한다. 창문 국소 선팅·가림 판별은 남아 있다(SCENARIOS E10) |

#### 위저드 상태 전이 (`hub/wizard.py` `WizardFSM`)

```mermaid
stateDiagram-v2
    [*] --> STANDBY
    STANDBY --> WELCOME: 화면 터치 1 (노드 기동)
    WELCOME --> ANALYZING: 화면 터치 2 (새 confirm_id, 조명 켬)
    ANALYZING --> SAFE: 3대 모두 3초 동안 미검출 + 통과 관문 통과
    ANALYZING --> WARNING: 1차 감지
    ANALYZING --> WARN_UNKNOWN: 모든 카메라 fault · 시간 초과 (unknown_as_safe=false일 때) · 통과 관문 사유
    ANALYZING --> ALERT: 사람 감지 max_retries(2)회째
    SAFE --> INBOUND: [차량 번호 입력] 또는 음성이 끝난 뒤 (조명 끔)
    INBOUND --> STANDBY: 번호 입력 → 입고 진행 안내(허가) 3초 / 무조작 60초
    WARNING --> Q1: 3초
    Q1 --> ANALYZING: 하차했습니다
    Q1 --> STANDBY: 첫 화면으로 / 무조작 30초
    WARN_UNKNOWN --> ANALYZING: 다시 확인
    WARN_UNKNOWN --> STANDBY: 첫 화면으로 / 무조작 30초
    WELCOME --> STANDBY: 무조작 30초
    ALERT --> MANAGER: 5초 (시연용 호출 완료, 조명 끔)
    MANAGER --> STANDBY: 5초
    note right of ALERT
        SOS 버튼은 대기 화면을 뺀 어느 단계에서든 여기로 온다
        admin_reset은 어디서든 STANDBY로
    end note
```

- 노드 기동(`nodes_active`)은 STANDBY에서만 거짓이다. A·B는 이 동안 추론을 쉰다(RGB는 하차 계수 때문에 계속 추론). v3 진입 확인은 N을 세는 동안만 대기 중에도 노드를 깨운다.
- 하트비트마다 버튼 입력을 `handle()`로 먼저 처리한 뒤 `step()`에서 분석 결과와 시간 경과를 본다. 둘 다 시간 제한 전이(`_expire()`)를 먼저 적용하므로, 제한 시각에 도착한 입력은 바뀐 화면 토큰 때문에 버려진다.
- 실패 횟수는 감지와 확인 불가(통과 관문 사유 포함)를 함께 센다. 통과하거나 처음으로 돌아가면 0이 된다.
- `SAFE`·`INBOUND` 동안은 판정을 EMPTY로 고정한다. `WARNING`·`Q1`·`WARN_UNKNOWN`은 분석 결과로 고정한다.
- 허가(`permit`)는 `INBOUND`에서 번호를 입력한 뒤(`inbound_go`)에만 참이다. 차량 번호는 그 안내 문구에만 쓰고 기록하지 않는다.

#### 위저드 용어표

문서는 아래 이름을 쓴다. 코드 이름은 `common/verdict.py`의 `WizardStep`, 화면 문구는 `ui/output_fsm.py`·`web/screen/app.js`에서 온다. 버튼 열은 위저드 패널 기준이다. 상단 SOS·도움말은 별도 버튼이다.

| 코드 | 문서 용어 | 색 | 화면 제목 | 버튼 |
|---|---|---|---|---|
| `STANDBY` | 대기 화면 | 꺼짐 | 로고 + 화면을 터치하면 시작합니다 | (화면 터치) |
| `WELCOME` | 인사 화면 | 꺼짐 | 안녕하세요. 멈춰 솔루션입니다 | AI 분석 시작 (화면 터치도 됨) |
| `ANALYZING` | 분석 중 | 노랑 | 잔류인원 감지 AI 분석중입니다 | (없음) |
| `SAFE` | 사람 없음 | 초록, 허가 없음 | 사람이 감지되지 않았습니다! | 차량 번호 입력 (누르지 않으면 음성이 끝난 뒤 자동) |
| `INBOUND` | 입고 | 초록 (번호 입력 뒤 허가) | 차량 번호를 입력해 주세요 → {번호} 입고를 진행합니다 | 번호 키패드 · 입고 |
| `WARNING` | 하차 확인 경고 | 빨강 | 하차를 확인해주십시오 | (없음, 3초) |
| `Q1` | 하차 확인 | 빨강 | 사람이 전부 하차했나요? | 하차했습니다 / 첫 화면으로 |
| `WARN_UNKNOWN` | 확인 불가 | 빨강 | 내부를 확인할 수 없습니다 | 예, 다시 확인합니다 / 첫 화면으로 |
| `ALERT` | 관리자 호출 (시연용) | 빨강 | 관리자 호출중입니다 | (없음, 5초) |
| `MANAGER` | 호출 완료 | 빨강 | 관리자 호출 완료 | (없음, 5초) |

- **분석·재분석**은 위저드의 분석 1회를 말한다. **재확인**은 위저드를 끈 자동 모드(`config/hub_c.yaml`)의 `confirm_id` 확인에만 쓴다. 메커니즘(`confirm_id`, `Report.confirm`)은 같다.
- `IDLE`·`CONFIRMED`는 위저드를 끈 이전 모드의 출력 상태다(§2). 위저드의 대기 단계 이름이 `STANDBY`인 이유는 이 `IDLE`과 섞이지 않게 하기 위해서다.

`node/confirm.py`의 `ConfirmTracker.step()`은 요청 뒤 촬영한 프레임으로 `empty`·`occupied`를 판단한다. 프레임 없는 장애도 요청 뒤에 판단했으면 `fault`로 보고한다. C의 `Inspection.step()`은 `empty`를 처음 받을 때만 RTT와 근거 나이 상한을 확인한다(받은 뒤에는 나이로 다시 무효로 만들지 않는다: P4 방지). 저장한 `empty`는 매 틱 다시 확인해, 그 노드가 무응답(`node_timeout_ms` 초과)이 되거나 `boot`가 바뀌거나 같은 번호에 대해 `empty`가 아닌 답(예: 재부팅 뒤 `pending`)을 보내면 버린다. 끊긴 동안 본 것을 C가 알 수 없기 때문이다. 그 노드는 새 `empty`를 보내야 통과 조건을 채운다. `node_timeout_ms`보다 짧은 끊김은 마지막 보고가 남아 있어 영향이 없다. `occupied`·`fault`는 막는 쪽이라 그대로 유지한다(저장한 `fault`는 같은 검사 안에서 `empty`로 바뀌지 않고 `occupied`로만 바뀐다). `node_timeout_ms`보다 짧은 끊김 동안 그 노드에 사람이 들어왔는데 다른 노드가 먼저 모두 답하면 통과할 수 있는 틈은 남는다(완화: Wi-Fi 절전 끄기 후 `node_timeout_ms` 축소). 제한 시간을 넘긴 틱부터는 새 `empty`를 받지 않는다.

현장 잠정값(`config/field/hub_c.yaml`)은 `max_retries: 2`(1차 경고 뒤 재분석 1회), `analysis_s: 3.0`, `light_settle_s: 0.5`, `input_timeout_s: 30.0`(WELCOME·Q1·WARN_UNKNOWN), `inbound_timeout_s: 60.0`, `notice_s: 3.0`, `alert_s: 5.0`, `manager_s: 5.0`, `confirm_timeout_s: 8.0`이다. 검사 프레임과 통신 수치는 [COMM_PROTOCOL.md §9.2](COMM_PROTOCOL.md#92-c--카메라-pi-검사-근거-교환), 실측 과제는 [SCENARIOS.md §5~6](SCENARIOS.md#5-수치)을 본다.

### 하차 인원과 측면 인원 (표시 전용, `psafe` + `psafe_v2`)

| 값 | 누가 | 상태 기계 | 쓰임 |
|---|---|---|---|
| RGB 하차 인원 M (`wizard.exit_count`) | RGB `node/exit_tracker.py` → C `hub/exit_count.py` `ExitCounter` | 세션 = 위저드가 STANDBY가 아닌 동안. 센 구간 = 터치 전 `exit_window_s`(120 s)부터 지금까지(앞 세션 끝 이후만). 노드 무응답·재부팅·누적값 감소면 None(모름) | 화면 "출입문 하차 감지 N명 (참고)". v3에서는 통과 관문의 M |
| 측면 인원 (`wizard.recap`) | A·B `psafe_v2` 녹화 분석 → C `hub/recap.py` `RecapStore` | 세션 = 노드 기동(`active`)이 거짓 → 참이 될 때 새 세션 번호. 대기 복귀·관리자 초기화·종료 때 삭제 | 화면 참고. 측면 > 하차면 `wizard.exit_gap` = 차이 ("차 안을 다시 살펴 주세요") |

#### v2 동결 트리거 (`psafe_v2/recording/trigger.py` `FreezeTrigger`)

측면 노드가 C의 `Control`만 보고 녹화 버퍼를 언제 잘라 분석할지 정한다. 새 메시지는 없다.

```mermaid
stateDiagram-v2
    [*] --> 판단보류
    판단보류 --> 대기: C 응답 + active 거짓 (또는 세션 번호 없음)
    대기 --> 세션: active 참 + 세션 번호 → FIRST 동결 (터치 전 하차 장면)
    세션 --> 세션: 첫 검사 요청 → SECOND 동결 (터치 ~ 검사 요청)
    세션 --> 대기: active 거짓 → 버퍼·결과 삭제
    note right of 판단보류
        C 무응답이면 아무 이벤트도 내지 않는다 (녹화는 계속)
    end note
```

- `freeze_needs_session: true`(현장): 세션 번호 없이 깨운 것(v3가 N을 세려고 깨운 경우)은 터치로 보지 않고 대기로 본다.
- 동결마다 8장 선별 → YOLO → 최소 인원 → C 업로드. 노드별로 두 번 중 큰 값을 쓰고, 측면 노드들의 합이 측면 인원이다.

### v3 진입 확인 (EntryFSM)

`psafe_v3/entry.py` `EntryFSM`(C, 순수 로직). `python -m psafe_v3`로 C를 실행할 때만 붙는다. 입구 문·창문 신호는 주입값이다([ENTRY_WINDOW_CHECK.md](ENTRY_WINDOW_CHECK.md)).

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> ARRIVED: 입구 문 열림 (하차 계수 시작 시각 기록)
    ARRIVED --> PROMPT: arrive_delay_s (5 s) → 음성 창문을 모두 내려 주세요
    PROMPT --> PROMPT: reprompt_s (10 s) 동안 창문 그대로 → 음성 한 번 더 (마지막)
    PROMPT --> COUNTING: 창문 열림 (A·B 깨움)
    PROMPT --> UNVERIFIED: 두 번째 안내 뒤 giveup_s (20 s) — ignored
    COUNTING --> COUNTED: settle_s + count_s (1 + 3 s), N = A + B ≥ 1 → 음성 창문을 올리고 내려 주세요
    COUNTING --> UNVERIFIED: 보고 없는 노드 (no_report) 또는 N = 0 (zero_occupants)
    ARRIVED --> UNVERIFIED: 화면 터치 (touched_early)
    PROMPT --> UNVERIFIED: 화면 터치 (touched_early)
    COUNTING --> UNVERIFIED: 화면 터치 (touched_early)
    note right of IDLE
        어느 단계든 입구 문 닫힘 → IDLE (N·기록 삭제)
    end note
```

통과 관문(`psafe_v3/extension.py` `EntryExtension.gate`, `WizardFSM.pass_gate`에 연결): 분석에서 모든 노드가 `empty`일 때만 묻고, 재분석마다 다시 묻는다.

| 조건 (위에서부터) | 결과 | 사유 |
|---|---|---|
| N 모름 (COUNTED가 아님) | WARN_UNKNOWN | `occupants_unverified` |
| M 모름 (RGB 무응답·끊김) | WARN_UNKNOWN | `exit_count_unknown` |
| N ≠ M | WARN_UNKNOWN | `occupant_mismatch` |
| N = M | SAFE | — |

- 남은 사람이 늦게 내려 RGB가 세면 재검사에서 N = M이 되어 풀린다. "비어 있음" 검사만으로는 풀리지 않는다(닫힌 선팅 창문 너머는 비어 보이기 때문).
- 사람 감지가 `max_retries`(현장 2)회째면 관리자 호출(ALERT, 시연용)이다. 확인 불가는 세지 않는다(다시 확인할 수 있는 `WARN_UNKNOWN`).
- N 합치기는 `sum`이다. 적게 세면 남은 사람이 있어도 N = M으로 통과할 수 있어서, 많이 세는 쪽(막히는 쪽)을 택했다. N = 0은 확정하지 않는다.

---

## 자동 재확인과 기존 DEC-012 사이클

아래 §0~4는 위저드를 끈 동작을 다룬다. 기본 `config/hub_c.yaml`은 A·B 자동 재확인, `config/hub_c_cycle.yaml`은 A·B·RGB의 DEC-012 자동 사이클 재현용이다. §5~6은 점검 이력과 후속 검증을 정리한다.

---

### 0. 요약

상태 기계는 2개가 아니라 **사슬처럼 이어진 여러 개**다. 앞 고리의 출력이 다음 고리의 입력이 되고, 모든 고리가 같은 원칙을 지킨다.

> **막는 쪽(사람 있음·확인 불가)으로는 즉시, 푸는 쪽(비었음)으로는 확인을 거쳐 천천히.**
> 어느 고리든 의심스러우면(끊김·오래됨·규격 위반) 막는 쪽으로 간다.

```
 카메라 Pi (A·B·RGB)                     판정 Pi (C)                                  출력 Pi (D)
 ┌───────────────────────┐   UDP     ┌──────────────────────────────┐   HTTP(SSE)  ┌──────────────────────────┐
 │ ① 카메라 상태 검사       │  200 ms   │ ③ 판정 (Aggregator)           │   200 ms     │ ⑤ 화면 JS: 그리기만       │
 │ ② 카메라 판단 FSM        │ ───────▶ │    EMPTY·OCCUPIED·             │ ──────────▶ │    1초 끊기면 스스로 빨강  │
 │    INIT·OCCUPIED·        │  Report  │    CHECKING·UNKNOWN + 사유     │  상태 JSON   │ ⑥ 출력 프로그램: 신호등·음성│
 │    VERIFYING·CLEAR·FAULT │          │ ③' 상위 사이클 FSM(선택)        │              │    1초 끊기면 빨강         │
 │ ②' 재확인 응답            │ ◀─────── │ ④ 출력 FSM(표시·허가)           │              │ ⑦ 신호등: 0.5초 감시      │
 │    pending·empty·…       │  Control │                               │              │ ⑧ 키오스크: JS 멈추면 빨강 │
 └───────────────────────┘ confirm_id └──────────────────────────────┘              └──────────────────────────┘
```

- **③은 "무엇이 사실인가"**, **④는 "그걸 어떻게 보여 줄까"**다. Android로 치면 ③이 도메인 상태, ④가 UI 상태(ViewModel의 UiState), ⑤~⑧은 View다.
- 모의 허가(`signal.permit`)는 ④에서 `EMPTY`와 허가 가능한 출력 상태를 확인하고, 사이클을 쓰면 `cycle.permit_allowed`도 확인한다. `config/hub_c_cycle.yaml`의 `STANDBY` 초록은 허가 없음이다(`standby_permit: false`).

---

### 1. 코드에 있는 상태 기계 목록

| # | 이름 | 어디서 | 코드 | 상태 | 하는 일 |
|---|---|---|---|---|---|
| ① | 카메라 상태 검사 | A·B | `node/health.py:42` `HealthMonitor.check` | (정상 / 사유) + 멈춤 연속 수 | 너무 어두움·밝음·화면 정지·빈 프레임이면 고장 사유를 낸다 |
| ② | **카메라 판단 FSM** | A·B | `node/fsm.py:33` `SafetyFSM` | INIT · OCCUPIED · VERIFYING · CLEAR · FAULT | 프레임마다 "내 카메라로는 사람이 있나" |
| ②' | 재확인 응답 | A·B | `node/confirm.py:43` `ConfirmTracker` | (없음) · pending · empty · occupied · fault | C가 재확인을 요청하면 요청 뒤 찍은 프레임으로 재확인한다. 요청 뒤 판단한 프레임 없는 장애도 `fault`로 답한다 |
| — | 판단 만료 | A·B | `node/pipeline.py:43` `expire_decision`, `:84` `expired_confirm` | — | 보고 직전에 판단이 600 ms보다 오래됐으면 FAULT로 바꿔 보낸다 (worker가 멈춘 경우) |
| — | 수신 신선도 | A·B·C | `common/peer.py:45` `PeerTracker` | 응답 / 무응답 (500 ms) · boot·seq | 상대가 살아 있는지, 메시지가 순서대로인지. 재시작(boot 변경)도 여기서 구분 |
| ③ | **판정 (안전 코어)** | C | `hub/aggregator.py:47` `Aggregator`, `:75` `step` | EMPTY · OCCUPIED · CHECKING · UNKNOWN (+ 사유) · confirm_id | 카메라 보고를 모아 "지금 사람이 없는가" 최종 안전 판정. 재확인 번호 발급·폐기 |
| ③' | **상위 사이클 FSM** (선택, DEC-012) | C | `hub/cycle.py:89` `CycleFSM.step` | STANDBY · INSPECTING · CONFIRMED | 검사 전·중·후의 선을 긋고, 진입 후 새로 발급된 `confirm_id`의 `EMPTY`와 RGB 순(net) 퇴장 인원(`exit_total - enter_total`)을 AND로 교차검증. `CONFIRMED` 뒤 재탑승(`enter_total` 증가) 시 재검사. 미달 시 `CHECKING`/`UNKNOWN`으로 강등(절대 상향 안 함) |
| ④ | **출력 FSM** | C | `ui/output_fsm.py:167` `OutputFsm` | STARTING · IDLE · CONFIRMED · CHECKING · OCCUPIED · OCCUPIED_BLOCKED · UNKNOWN · SHUTDOWN | 판정(+ 사이클) → 화면 문구·색·요청 행동·음성·허가. `CycleFSM` 활성 시 `_seen_person` 추측을 쓰지 않음 |
| ⑤ | 화면 수신 | D (화면 실행기가 띄운 웹 화면) | `web/screen/app.js` `createReceiver` | 연결 중 · 정상 · 끊김 · 버전 불일치 · 잘못된 메시지 | 받은 그대로 그림. 1초 무수신·규격 위반이면 빨강 |
| ⑥ | 출력 프로그램 수신 | D (Python) | `ui/receiver.py:14` `StateReceiver`, `ui/sinks.py:49` `VoiceSink` | 같음 + 음성 seq | 1초 초과 무수신 또는 규격 오류면 빨강 + `link_lost` 음성 요청 1회 |
| ⑦ | 신호등 | D | **GPIO LED** `ui/gpio_led.py` `LedSink` (+ `deploy/pi_d/output_runner.py` `RedHold`) | 빨강 · 노랑 · 초록 | 내부 감시가 500 ms 초과 무갱신을 확인하면 빨강. 출력 자식이 종료되면 실행기가 감지하고 빨강 유지를 시도한다 |
| W | 터치 위저드 | C | `hub/wizard.py` `WizardFSM` | STANDBY · WELCOME · ANALYZING · SAFE · INBOUND · WARNING · Q1 · WARN_UNKNOWN · ALERT · MANAGER | 현장 흐름. 위 "위저드 상태 전이" |
| V2 | 하차 장면 동결 | A·B | `psafe_v2/recording/trigger.py` `FreezeTrigger` | 판단 보류 · 대기 · 세션 (FIRST · SECOND 동결) | 녹화 버퍼를 언제 잘라 분석할지 |
| V3 | 진입 확인 | C | `psafe_v3/entry.py` `EntryFSM` | IDLE · ARRIVED · PROMPT · COUNTING · COUNTED · UNVERIFIED | 탑승 인원 N. 통과 관문 N = M |
| ⑧ | 화면 멈춤 감시 | D | `deploy/pi_d/app_kiosk.py:172` `_watchdog`, `web/screen/app.js:196` `beat` | 정상 / 대체 빨간 화면 | 화면 JS가 얼거나 그리기를 멈추면 빨강 + 다시 불러오기 |

RGB 추적기(`node/exit_tracker.py`)는 부팅 이후 누적 퇴장·재진입 카운터를 보고한다. 위저드를 끈 DEC-012 사이클은 기준선 대비 변화를, 현장 위저드는 `hub/exit_count.py`의 하차 인원 M을 쓴다. 현장 RGB는 `exit_tracker`를 켜고 대기 중에도 추론하며(`rest_on_standby: false`), 모든 검사에도 참여한다. [RGB 현장 설정](../config/field/node_rgb.yaml)

---

### 2. 사슬: 고리와 고리 사이에 무엇이 오가나

| 고리 | → | 다음 고리 | 넘기는 것 | 주기 | 끊기면 |
|---|---|---|---|---|---|
| ① 상태 검사 | → | ② 카메라 FSM | 고장 사유 (없으면 None) | 프레임마다 | — (같은 프로세스) |
| ② 카메라 FSM | → | ②' 재확인 응답 | 판단(Decision): 상태·사람 수·촬영 시각 | 프레임마다 | — |
| ②·②' | → | ③ 판정 | **Report**: 상태, 사람 수, 근거 나이, confirm_id에 대한 답, 왕복 시간용 echo | 200 ms | 500 ms 무응답 → 그 카메라 `timeout` → **UNKNOWN** |
| ③ 판정 | → | ②' 재확인 응답 | **Control**: 현재 confirm_id (없으면 null) | 200 ms | 무수신 500 ms 초과 시 작업 스레드에 요청을 주지 않는다. 작업 스레드가 이를 관찰하면 응답·카운터를 초기화한다. 같은 `(boot, confirm_id)`로 복구하면 원래 요청 시각을 쓴다 |
| ③ 판정 | → | ④ 출력 FSM | **Verdict**: 종류, 사유, 카메라별 상태 | 200 ms (같은 프로세스) | — |
| ④ 출력 FSM | → | ⑤·⑥ | **상태 JSON v1**: display, voice, signal(light·permit), verdict, nodes | 200 ms, 바뀌지 않아도 보냄 | 1초 무수신 → D가 스스로 **빨강** |
| ⑥ 출력 프로그램 | → | ⑦ 신호등 | GPIO LED: `signal.light` 색 그대로 | 200 ms | 500 ms 초과 무갱신 → 다음 감시 틱에서 **빨강** |

판정 ③과 출력 ④는 `hub/runner.py`의 `Hub.tick()`에서 이어진다. 위저드가 비활성인 경우
`Aggregator.step()` → (`CycleFSM.step()`, 활성 시) → `StateServer.show(verdict)` → `OutputFsm.step(verdict)` → JSON → SSE 순서로 부른다.
**④는 ③의 결과를 받아 바꾸기만 하고, ③에 아무것도 돌려주지 않는다** (단방향).

#### ③ 판정 → ④ 출력 FSM 대응표

아래 표는 위저드와 사이클을 모두 끈 기본 설정 기준이다. DEC-012 사이클의 흐름은 §4에 있다.

```
 표시 단계 (SSE v1)       │ IDLE               │ WARNING             │ BLOCKED
 ────────────────────────┼───────────────────┼────────────────────┼─────────────────────────────────────────────
 ④ 출력 상태              │ IDLE · CONFIRMED   │ CHECKING · OCCUPIED │ STARTING · UNKNOWN · SHUTDOWN · OCCUPIED_BLOCKED
 ────────────────────────┼───────────────────┼────────────────────┼─────────────────────────────────────────────
 ③ 판정 종류              │ EMPTY              │ CHECKING · OCCUPIED │ UNKNOWN · OCCUPIED(오래 지속)
```

- **표시 단계**는 현행 SSE v1의 화면 색이다. `display.level`로 나간다. 초록 단계 이름이 `IDLE`이다.
- **출력 상태**는 ④가 정하는 상태(`state`). 초록 단계 안에 `IDLE`(대기)과 `CONFIRMED`(검사 완료) 두 가지가 있다. 출력 상태 `IDLE`과 표시 단계 `IDLE`은 이름만 같고 층이 다르다.
- **판정 사유** `confirmed`는 ③이 "재확인을 통과했다"는 뜻으로 EMPTY에 붙이는 값이다. 대기·검사 완료 모두 같은 값이며, 출력 상태 `CONFIRMED`·음성 `confirmed`와는 다른 것이다.

| ③ 판정 (사유) | ④가 보는 조건 | ④ 출력 상태 | 표시 단계 | 화면 제목 | 허가 | 음성 |
|---|---|---|---|---|---|---|
| (첫 판정 전) | — | STARTING | BLOCKED 🔴 | 확인할 수 없습니다 | ✗ | — |
| UNKNOWN (`A_init`, `A_timeout`, `B_fault`, `A_stale`, `A_no_rtt`, `confirm_timeout`, `confirm_fault_A`) | 사유가 `shutdown`이 아님 | UNKNOWN | BLOCKED 🔴 | 확인할 수 없습니다 | ✗ | unknown |
| UNKNOWN (`shutdown`) | 사유가 `shutdown` | SHUTDOWN | BLOCKED 🔴 | 확인할 수 없습니다 (시스템이 멈췄습니다) | ✗ | — |
| OCCUPIED (`person_A`, `person_B`) | `occupied_block_s` 전 | OCCUPIED | WARNING 🟡 | 차량 안에 사람이 있습니다 + 내부 확인 | ✗ | occupied |
| OCCUPIED (〃) | `occupied_block_s` 이상 지속 (지금은 끔) | OCCUPIED_BLOCKED | BLOCKED 🔴 | 운행할 수 없습니다 | ✗ | blocked |
| CHECKING (`A_verifying`: **확인 중**, 카메라가 3초 대기 중) | — | CHECKING | WARNING 🟡 | 확인 중입니다 | ✗ | checking |
| CHECKING (`confirming`: **재확인 중**, C가 새 프레임으로 다시 물어봄) | — | CHECKING | WARNING 🟡 | 확인 중입니다 | ✗ | checking |
| EMPTY (`confirmed`) | 켜진 뒤 아직 사람(OCCUPIED)을 못 봄 | **IDLE** (대기) | IDLE 🟢 | 대기 중입니다 | **✓** | — |
| EMPTY (`confirmed`) | 사람을 본 뒤 | **CONFIRMED** (검사 완료) | IDLE 🟢 | 확인이 끝났습니다 | **✓** | confirmed |

화면 본문은 초록 두 상태 모두 "승하차장 안에 사람이 없습니다."다.

- "확인 중"과 "재확인 중"은 **판정 사유만 다르고 화면은 같다.** 이용자에게는 같은 "기다려 주세요"라서 일부러 합쳤다. 디버그 화면(`?debug=1`)에서는 사유가 보인다.
- **STARTING은 사이클의 일부가 아니다.** C가 켜진 뒤 첫 판정 전(최대 0.2초)에 **한 번만** 나오고 다시 돌아가지 않는다. 켜질 때 흐름: STARTING → UNKNOWN(카메라 보고 전·INIT) → CHECKING(VERIFYING 3초 → 재확인) → **IDLE**.
- **초록 출력 상태는 두 가지다: IDLE(대기)과 CONFIRMED(검사 완료).** 판정은 둘 다 EMPTY이고 허가도 같다. 다른 것은 이력뿐이다. 시스템이 차가 들어왔는지 모르기 때문에 "사람을 봤는가"로 나눈 것이다 (2026-11-30). `confirmed_hold_s`를 주면 CONFIRMED가 그만큼 이어진 뒤 IDLE로 돌아간다(차가 떠났다고 봄). 기본은 다음 사람이 나타날 때까지 CONFIRMED 유지.
  - 한계: 차가 떠난 것을 모르므로 기본 설정에서는 다음 차가 올 때까지 "확인이 끝났습니다"가 남는다. 선팅으로 사람이 안 보이는 차는 들어와도 IDLE로 보인다(§5-4·5-5).
  - 샘플 파일: `idle.json` = 출력 상태 IDLE, `confirmed.json` = 출력 상태 CONFIRMED.
- 신호등: GPIO LED는 빨강·노랑·초록을 그대로 켠다.

---

### 3. 고리별 규칙

#### ② 카메라 판단 FSM (`node/fsm.py`)

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> OCCUPIED: 사람 1프레임
    INIT --> VERIFYING: 사람 없음
    OCCUPIED --> VERIFYING: 사람 없음 (첫 깨끗한 프레임)
    VERIFYING --> OCCUPIED: 사람 1프레임
    VERIFYING --> CLEAR: 3초 동안 + 10프레임 연속 사람 없음
    CLEAR --> OCCUPIED: 사람 1프레임
    INIT --> FAULT: 이상
    OCCUPIED --> FAULT: 이상
    VERIFYING --> FAULT: 이상
    CLEAR --> FAULT: 이상
    FAULT --> VERIFYING: 정상 5프레임 (CLEAR로 바로 가지 않음)
    FAULT --> OCCUPIED: 사람 1프레임
```

- 이상 = 카메라 상태 검사 실패(①), 오래된 프레임(500 ms 초과), 프레임 사이 공백, 프레임 순서 뒤바뀜, 검출기 오류, 프레임 없음.
- 사람 판정 = ROI(감시 구역)에 닿는 `person` 박스, 신뢰도 `person_conf_low` 이상.
- 설정: `config/node_a.yaml` `clear_time_s: 3.0`, `clear_min_frames: 10`, `fault_recover_frames: 5`, `max_frame_age_ms: 500`.

#### ②' 재확인 응답 (`node/confirm.py`)

```
 C가 새 confirm_id를 보냄 → pending ──요청 뒤 프레임 10장 연속 깨끗함──→ empty
                              │
                              ├── 사람 ──→ occupied
                              └── 이상 ──→ fault
 최종 응답은 같은 요청에서 고정된다. 작업 스레드가 요청 없음(None)을 보면 초기화한다.
```

- `empty`·`occupied`는 요청을 받은 뒤 찍은 프레임으로 판단한다. 요청 뒤 판단한 프레임 없는 장애도 `fault`로 답한다.
- 설정: `config/node_a.yaml` `link.confirm_frames: 10`.

#### ③ 판정 (`hub/aggregator.py`) — 위에서부터 먼저 맞는 것

"판정 표" 열의 ①~⑥은 시험 도구 `tools/fake_nodes.py`가 쓰는 번호다.


| 순서 | 판정 표 | 조건 | 판정 | confirm_id |
|---|---|---|---|---|
| 1 | ① | 응답 중인 카메라에서 사람 수 > 0, OCCUPIED 또는 같은 번호의 재확인 답 occupied | OCCUPIED | 버림 |
| 2 | ② | 무응답 · FAULT · INIT, 또는 CLEAR 노드의 RTT 미확인·근거 없음·근거가 1초보다 오래됨 | UNKNOWN | 버림 |
| 3 | ③ | 어느 카메라든 아직 CLEAR가 아님 (VERIFYING) | CHECKING (`A_verifying`) | 버림 |
| 4 | ④ | 모두 CLEAR + 신선 → confirm_id가 없으면 **새로 발급** | | 유지 |
| 4a | ⑥ | 어느 카메라든 재확인 답이 fault | UNKNOWN (`confirm_fault_A`) | 버림 |
| 4b | ⑤ | 모든 카메라가 이 번호에 empty | **EMPTY** (`confirmed`) | 유지 |
| 4c | ⑥ | 유효한 답이 부족한 판정 틱에서 발급 후 3초 초과 | UNKNOWN (`confirm_timeout`) | 버림 → **다음 주기에 새로 발급** |
| 4d | ④ | 그 밖 | CHECKING (`confirming`) | 유지 |

- confirm_id는 조건이 한 번이라도 깨지면 버린다 → 다시 EMPTY가 되려면 처음부터 새 재확인.
- 노드의 재확인 답은 같은 요청에서 고정된다. 이후 사람 감지는 최신 `count`·`state`로 반영한다. 판단이 만료되면 노드는 송신 단계에서 해당 답을 `fault`로 보고한다.
- 설정: `config/hub_c.yaml` `node_timeout_ms: 500`, `max_evidence_age_ms: 1000`, `confirm_timeout_s: 3.0`.

#### ④ 출력 FSM (`ui/output_fsm.py`)

- 상태 결정은 위 대응표 그대로다. 자체로 갖는 것은 두 가지뿐이다:
  - OCCUPIED가 `occupied_block_s` 이상 이어지면 OCCUPIED_BLOCKED (기본·실기 설정은 끔)
  - 음성 타이밍은 음성이 지정된 상태에 적용한다. 더 엄격해지면 즉시 요청하고, 풀리거나 같은 수준으로 바뀌면 마지막 음성에서 3초(`voice_gap_s`) 간격을 둔다.
- 사이클을 끈 설정에서는 사람 감지 이력과 `confirmed_hold_s`로 IDLE / CONFIRMED를 나눈다.
- 허가는 `EMPTY` + `IDLE` 또는 `CONFIRMED`인 초록 출력 상태 + 사이클 조건(활성 시 `cycle.permit_allowed`)을 모두 확인한다(`step()`).

#### ⑤~⑧ 출력 Pi(D) 쪽 안전장치

| 무엇이 멈추나 | 누가 잡나 | 얼마 만에 | 결과 |
|---|---|---|---|
| C가 멈춤 / C–D 연결 끊김 | ⑤ 화면 JS, ⑥ 출력 프로그램 | 마지막 유효 수신 후 1초 초과, 각 갱신 틱 | 화면·신호등 빨강, `link_lost` 음성 요청 1회 |
| D 출력 갱신 중단 / 출력 자식 종료 | ⑦ LED 내부 감시 / 실행기 `RedHold` | 갱신 중단은 500 ms 초과를 100 ms마다 확인. 자식 종료는 실행기가 500 ms마다 확인 | 내부 감시는 빨강을 요청한다. 자식 종료 시 실행기가 빨강 유지를 시도한다. Pi D 전체가 멈추면 마지막 색이 남을 수 있다(ARCHITECTURE §10 W9) |
| 화면 JS가 얼거나 그리기 예외 | ⑧ 키오스크 감시 · CSS 덮개 | CSS 1.5초. 키오스크는 1초마다 점검해 그리기 2초 초과 또는 JS 응답 3초 초과를 감지(증상별 약 2~4초) | 빨간 대체 화면 → 다시 불러오기 |
| 규격 위반 메시지 (초록인데 EMPTY 아님 등) | ⑤·⑥ (`contract.py`와 같은 규칙) | 즉시 | 빨강, 출력 프로그램은 `link_lost` 음성을 1회 요청. 재연결 뒤 같은 음성이 다시 나올 수 있음 |

---

### 4. DEC-012 사이클의 상태 전이

| 상위 상태 | 조건과 전이 | C 판정·D 출력 |
|---|---|---|
| `STANDBY` | RGB 차량 존재가 `car_enter_ticks` 연속이거나 A·B 내부 인원 감지 시 `INSPECTING`. 진입 당시 `confirm_id`를 폐기 | 안전 코어 `EMPTY`이면 D는 `IDLE` 초록. 사이클 재현 설정은 `standby_permit: false` |
| `INSPECTING` | 진입 뒤 새 `confirm_id`의 `EMPTY`와 RGB 순퇴장 인원 ≥ `max(min_exits, peak_inside)`를 함께 충족하면 `CONFIRMED`. `peak_inside`는 A·B 관측 최대값 | 퇴장 조건 대기 중 `CHECKING(exit_count_wait)`. `EMPTY`에서 불일치가 15초 지속되면 `UNKNOWN(exit_count_mismatch)` |
| `CONFIRMED` | RGB의 차 문 방향 재진입 또는 A·B 사람 재감지 시 `INSPECTING`. 재진입 집계로 시작한 검사는 퇴장 증가분 ≥ `max(재진입 증가분, peak_inside)`가 필요 | 안전 코어 `EMPTY`를 유지할 때만 모의 허가. 외부 RGB만 사람을 보면 `OCCUPIED`로 차단하되 상위 상태 유지 |
| 복귀 | `CONFIRMED`에서 코어 `EMPTY`인 채 RGB 차량 없음이 `car_leave_s` 동안 지속되면 `STANDBY` | 사이클 재현 설정에서 대기 허가 없음 |

EXP-016에서 `INSPECTING` 진입을 관찰했다. 오전 6회와 오후 시연에서 상위 사이클 `CONFIRMED` 도달 기록은 없다. 초록 출력은 모의 허가 또는 사이클 완료의 증거로 사용하지 않는다.

---

### 5. 점검 결과와 남은 문제

| # | 무엇 | 왜 문제인가 | 근거 | 제안 | 우선 |
|---|---|---|---|---|---|
| 5-1 | **재확인 시간 초과 때 화면이 0.2초 빨강으로 깜빡이고 "확인할 수 없습니다" 음성이 3초마다 반복** | ③ 4c: 시간 초과 → UNKNOWN 한 주기 → 다음 주기에 새 번호로 다시 CHECKING. ④는 더 엄격해질 때 음성을 즉시 내므로 매번 "확인할 수 없습니다". 원인이 안 풀리면 약 3.2초 주기로 반복 | [EXPERIMENTS.md](EXPERIMENTS.md) **E-23** (EXP-010, 유실 20%에서 관찰, 미측정), `hub/aggregator.py:112-114`, `tests/hub/test_aggregator.py` `test_confirm_timeout_and_retry` (UNKNOWN 다음 주기 CHECKING을 확인하는 테스트). 출력 FSM과 이어 붙인 시뮬레이션에서 3.2초·6.4초에 빨강 1주기씩 확인 | 첫 시간 초과는 CHECKING 유지 + 새 번호로 재시도(사유 `confirm_retry`), **연속 2~3번 실패하면 UNKNOWN**. 노랑·빨강 모두 허가 없음이라 안전은 같다 | 높음 |
| 5-2 | 검사 소요 시간 | 요청 뒤 촬영한 프레임과 보고·판정·통신 시간이 필요 | EXP-014의 B 단독 재확인 2.2초는 이전 시험 기록. 현장 위저드 설정은 `confirm_frames: 10`, `confirm_timeout_s: 8.0` | A·B·RGB 동시 시험에서 소요 시간 측정(SCENARIOS F2) | 높음 |
| 5-3 | RGB 역할과 표시 | 현장 위저드의 RGB는 필수 검사 노드다. 화면에서 감지 노드와 확인 불가 노드를 구분한다 | `config/field/hub_c.yaml`, `web/screen/app.js`의 `wizardInfoText()` | 외부 화면 앞을 ROI에서 제외하고 역할·성능 확인(SCENARIOS E15) | 실기 검증 필요 |
| 5-4 | 선팅으로 사람이 안 보이면 초록이 될 수 있음 | 전체 밝기 검사는 창문 영역 가시성을 보장하지 못함 | `node/health.py`, SCENARIOS E10 | 실제 차량의 선팅·가림으로 가시성 기준 검증 | 최우선 |
| 5-5 | DEC-012 교차검증이 실기에서 완료되지 않음 | RGB 퇴장 집계 누락 또는 불일치로 검사 대기·차단(§4) | EXP-016, E-33 | 현재 위저드의 현장 시험은 [SCENARIOS.md §6](SCENARIOS.md#6-현장-시험-지표) 참조 | 실기 검증 필요 |
| 5-6 | C가 재시작하면 D가 첫 음성을 놓칠 수 있음 | ⑥ `VoiceSink`는 `voice.seq`가 **바뀔 때만** 재생하는데, C가 재시작하면 seq가 1부터 다시 시작한다. 재시작 전 마지막 값과 같으면 그 음성을 건너뛴다 | `ui/sinks.py:49-77` | **반영됨:** 다시 연결되면 `_last_seq`를 지운다 (`on_reconnect`, 화면 JS의 seq 처리와 같은 방식). C 재시작 없이 Wi-Fi만 끊겼다 붙어도 현재 음성을 한 번 더 말한다 | 낮음 |
| 5-7 | "확인 중"과 "재확인 중"이 구분되지 않아 팀이 헷갈림 | 의도된 설계지만 문서가 없었다 | §2 대응표 | 이 문서로 해결. 필요하면 디버그 화면에 사유를 한글로 표시 | 낮음 |

#### 확인한 구현 규칙

- **허가 검사** — C의 `OutputFsm.step()`이 `Verdict.safe`와 출력 상태로 `signal.permit`을 정한다. D의 `contract.py`·`app.js`는 초록·`EMPTY` 조건에 더해 위저드 단계가 `INBOUND`(번호 입력 뒤)인지 검사한다.
- **재시작 구분** — UDP는 `boot`로 상대 재시작을 구분한다. 노드별 최근 이전 `boot` 8개를 거부한다. UDP `seq` 범위는 0~`2^53−1`이다. C의 Control `seq`와 최초 `confirm_id`는 임의 값으로 시작한다.
- **멈춘 worker** — 보고 직전 `expire_decision`이 600 ms 넘은 판단을 FAULT로 바꾸고, 재확인 답도 fault로 바꾼다.
- **시계 차이** — 보드끼리 시각을 비교하지 않는다. 근거 나이 = 카메라가 잰 나이 + 왕복 시간 + C가 받은 뒤 지난 시간 (모두 각자 시계의 길이).

---

### 6. 후속 검증

- 위저드 성공률·소요 시간·오탐·미탐·확인 불가·화면 전환은 [SCENARIOS.md §6](SCENARIOS.md#6-현장-시험-지표)을 따른다. 잔류 인원 미탐과 선팅·가림·숙인·누운 자세를 우선 확인한다.
- Q2 대기·허가 유지 중 재진입 감지는 범위 밖이다(DEC-013).
