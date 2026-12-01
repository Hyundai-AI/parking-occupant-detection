# 상태 기계(FSM) 한눈에 보기 — 차 한 대의 사이클

- 작성: 2026-11-30 · 기준 코드: `main` (39e2b78) + 출력 상태 초록 두 가지 IDLE(대기) · CONFIRMED(검사 완료) (이 브랜치)
- 목적: 코드 곳곳에 있는 상태 기계를 **한 장에** 모으고, 차가 들어와서 사람이 내리고 나갈 때까지 **각 상태 기계가 어떻게 이어서 움직이는지** 따라가 본다. 점검하면서 찾은 빈틈은 §5에 적었다.
- 관련: [ARCHITECTURE.md](ARCHITECTURE.md) §3~5 · [UI_SCREEN.md](UI_SCREEN.md) §3.2·§4

---

## 0. 요약

상태 기계는 2개가 아니라 **사슬처럼 이어진 여러 개**다. 앞 고리의 출력이 다음 고리의 입력이 되고, 모든 고리가 같은 원칙을 지킨다.

> **막는 쪽(사람 있음·판단 불가)으로는 즉시, 푸는 쪽(비었음)으로는 확인을 거쳐 천천히.**
> 어느 고리든 의심스러우면(끊김·오래됨·규격 위반) 막는 쪽으로 간다.

```
 카메라 Pi (A·B)                         판정 Pi (C)                                  출력 Pi (D)
 ┌───────────────────────┐   UDP     ┌──────────────────────────────┐   HTTP(SSE)  ┌──────────────────────────┐
 │ ① 카메라 상태 검사       │  200 ms   │ ③ 판정 (Aggregator)           │   200 ms     │ ⑤ 화면 JS: 그리기만       │
 │ ② 카메라 판단 FSM        │ ───────▶ │    EMPTY·OCCUPIED·             │ ──────────▶ │    1초 끊기면 스스로 빨강  │
 │    INIT·OCCUPIED·        │  Report  │    CHECKING·UNKNOWN + 사유     │  상태 JSON   │ ⑥ 출력 프로그램: 신호등·음성│
 │    VERIFYING·CLEAR·FAULT │          │ ④ 출력 FSM                     │              │    1초 끊기면 빨강         │
 │ ②' 재확인 응답            │ ◀─────── │    무엇을 보여 줄지·허가 여부    │              │ ⑦ 신호등: 0.5초 멈추면 빨강│
 │    pending·empty·…       │  Control │                               │              │ ⑧ 키오스크: JS 멈추면 빨강 │
 └───────────────────────┘ confirm_id └──────────────────────────────┘              └──────────────────────────┘
```

- **③은 "무엇이 사실인가"**, **④는 "그걸 어떻게 보여 줄까"**다. Android로 치면 ③이 도메인 상태, ④가 UI 상태(ViewModel의 UiState), ⑤~⑧은 View다.
- 운행 허가(초록 + permit)는 **③이 EMPTY일 때 ④의 `step()` 한 군데서만** (④가 IDLE이든 CONFIRMED든) 나온다 (`ui/output_fsm.py` `step()`).

---

## 1. 코드에 있는 상태 기계 목록

| # | 이름 | 어디서 | 코드 | 상태 | 하는 일 |
|---|---|---|---|---|---|
| ① | 카메라 상태 검사 | A·B | `node/health.py:16` `HealthMonitor.check` | (정상 / 사유) + 멈춤 연속 수 | 너무 어두움·밝음·화면 정지·빈 프레임이면 고장 사유를 낸다 |
| ② | **카메라 판단 FSM** | A·B | `node/fsm.py:33` `SafetyFSM` | INIT · OCCUPIED · VERIFYING · CLEAR · FAULT | 프레임마다 "내 카메라로는 사람이 있나" |
| ②' | 재확인 응답 | A·B | `node/confirm.py:43` `ConfirmTracker` | (없음) · pending · empty · occupied · fault | C가 재확인을 요청하면 **요청 뒤에 찍은 프레임만으로** 다시 확인해 답한다 |
| — | 판단 만료 | A·B | `node/runners.py:45` `expire_decision`, `:96` `expired_confirm` | — | 보고 직전에 판단이 600 ms보다 오래됐으면 FAULT로 바꿔 보낸다 (worker가 멈춘 경우) |
| — | 수신 신선도 | A·B·C | `common/peer.py:45` `PeerTracker` | 응답 / 무응답 (500 ms) · boot·seq | 상대가 살아 있는지, 메시지가 순서대로인지. 재시작(boot 변경)도 여기서 구분 |
| ③ | **판정 (안전 코어)** | C | `hub/aggregator.py:36` `Aggregator.step` | EMPTY · OCCUPIED · CHECKING · UNKNOWN (+ 사유) · confirm_id | 카메라 보고를 모아 "지금 사람이 없는가" 최종 안전 판정. 재확인 번호 발급·폐기 |
| ③' | **상위 사이클 FSM** (선택, DEC-012) | C | `hub/cycle.py:52` `CycleFSM.step` | STANDBY · INSPECTING · CONFIRMED | 검사 전·중·후의 선을 긋고, 진입 후 새로 발급된 `confirm_id`의 `EMPTY`와 RGB 순(net) 퇴장 인원(`exit_total - enter_total`)을 AND로 교차검증. `CONFIRMED` 뒤 재탑승(`enter_total` 증가) 시 재검사. 미달 시 `CHECKING`/`UNKNOWN`으로 강등(절대 상향 안 함) |
| ④ | **출력 FSM** | C | `ui/output_fsm.py:122` `OutputFsm` | STARTING · IDLE · CONFIRMED · CHECKING · OCCUPIED · OCCUPIED_BLOCKED · UNKNOWN · SHUTDOWN | 판정(+ 사이클) → 화면 문구·색·요청 행동·음성·허가. `CycleFSM` 활성 시 `_seen_person` 추측을 쓰지 않음 |
| ⑤ | 화면 수신 | D (화면 실행기 `app_kiosk.py` 안의 JS) | `web/screen/app.js:64` `createReceiver` | 연결 중 · 정상 · 끊김 · 버전 불일치 · 잘못된 메시지 | 받은 그대로 그림. 1초 무수신·규격 위반이면 빨강 |
| ⑥ | 출력 프로그램 수신 | D (Python) | `ui/receiver.py:14` `StateReceiver`, `ui/sinks.py:49` `VoiceSink` | 같음 + 음성 seq | 신호등·음성. 1초 무수신이면 빨강 + "확인할 수 없습니다" 1번 |
| ⑦ | 신호등 | D | **기본: GPIO LED** `ui/gpio_led.py:58` `LedSink` (+ `deploy/pi_d/output_runner.py:93` `RedHold`) · 선택: ESP32 `ui/sinks.py:14` `signal_decision` → `firmware/esp32/psafe_gate/psafe_gate.ino:39` | 빨강 · 노랑 · 초록 (한 색만) | 갱신이 500 ms 멈추면 빨강. 출력 프로그램이 죽어 있는 동안은 실행기가 빨강을 잡아 둔다. ESP32를 쓰면 펌웨어 워치독이 500 ms 뒤 N |
| ⑧ | 화면 멈춤 감시 | D | `deploy/pi_d/app_kiosk.py:172` `_watchdog`, `app.js:144` `beat` | 정상 / 대체 빨간 화면 | 화면 JS가 얼거나 그리기를 멈추면 빨강 + 다시 불러오기 |

**사이클 FSM 적용 현황 (2026-11-30, DEC-012):** 차 한 대 단위의 **상위 사이클 FSM(`hub/cycle.py`)**과 RGB 차량·퇴장 추적기(`node/exit_tracker.py`)가 구현되었다(`config/hub_c_cycle.yaml`, `config/node_rgb.yaml`). 기본 설정(`config/hub_c.yaml`)은 아직 A·B 2대 기준(`cycle` 미활성)이며, RGB를 연결할 때 `hub.cycle.enabled: true`로 켠다. 무한 미닫힘(카운트 불일치 지속) 복구 휴리스틱은 TODO 슬롯으로 두었다.

---

## 2. 사슬: 고리와 고리 사이에 무엇이 오가나

| 고리 | → | 다음 고리 | 넘기는 것 | 주기 | 끊기면 |
|---|---|---|---|---|---|
| ① 상태 검사 | → | ② 카메라 FSM | 고장 사유 (없으면 None) | 프레임마다 | — (같은 프로세스) |
| ② 카메라 FSM | → | ②' 재확인 응답 | 판단(Decision): 상태·사람 수·촬영 시각 | 프레임마다 | — |
| ②·②' | → | ③ 판정 | **Report**: 상태, 사람 수, 근거 나이, confirm_id에 대한 답, 왕복 시간용 echo | 200 ms | 500 ms 무응답 → 그 카메라 `timeout` → **UNKNOWN** |
| ③ 판정 | → | ②' 재확인 응답 | **Control**: 현재 confirm_id (없으면 null) | 200 ms | 500 ms 무응답 → 카메라 쪽 요청 폐기 → 답 없음 → C에서 EMPTY 불가 |
| ③ 판정 | → | ④ 출력 FSM | **Verdict**: 종류, 사유, 카메라별 상태 | 200 ms (같은 프로세스) | — |
| ④ 출력 FSM | → | ⑤·⑥ | **상태 JSON v1**: display, voice, signal(light·permit), verdict, nodes | 200 ms, 바뀌지 않아도 보냄 | 1초 무수신 → D가 스스로 **빨강** |
| ⑥ 출력 프로그램 | → | ⑦ 신호등 | GPIO LED: `signal.light` 색 그대로 · ESP32: 5바이트 패킷 (STATE, SAFE) | 200 ms | 500 ms 갱신 없음 → **빨강** (ESP32는 N) |

판정 ③과 출력 ④가 이어지는 방식은 단순하다: `hub/runner.py:94` `Hub.tick()`이 200 ms마다
`Aggregator.step()` → (`CycleFSM.step()`, 활성 시) → `StateServer.show(verdict)` → `OutputFsm.step(verdict)` → JSON → SSE 순서로 부른다.
**④는 ③의 결과를 받아 바꾸기만 하고, ③에 아무것도 돌려주지 않는다** (단방향).

### ③ 판정 → ④ 출력 FSM 대응표

먼저 **층**을 구분한다. 같은 단어(IDLE, confirmed)가 서로 다른 층에서 쓰여 헷갈리기 쉽다.

```
 표시 단계 (DEC-007, 색)  │ IDLE 🟢            │ WARNING 🟡          │ BLOCKED 🔴
 ────────────────────────┼───────────────────┼────────────────────┼─────────────────────────────────────────────
 ④ 출력 상태              │ IDLE · CONFIRMED   │ CHECKING · OCCUPIED │ STARTING · UNKNOWN · SHUTDOWN · OCCUPIED_BLOCKED
 ────────────────────────┼───────────────────┼────────────────────┼─────────────────────────────────────────────
 ③ 판정 종류              │ EMPTY              │ CHECKING · OCCUPIED │ UNKNOWN · OCCUPIED(오래 지속)
```

- **표시 단계**는 화면 색(DEC-007). `display.level`로 나간다. 초록 단계 이름이 `IDLE`이다.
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
- 신호등: 기본 구성(GPIO LED)은 빨강·노랑·초록을 그대로 켠다. ESP32 구성은 지금 펌웨어가 Y/N 두 가지만 켜므로 노랑이 빨강처럼 보인다 (ARCHITECTURE §10 W7).

---

## 3. 고리별 규칙

### ② 카메라 판단 FSM (`node/fsm.py`)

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

### ②' 재확인 응답 (`node/confirm.py`)

```
 C가 새 confirm_id를 보냄 → pending ──요청 뒤 프레임 10장 연속 깨끗함──→ empty
                              │                                         │
                              ├── 사람 ──→ occupied (이 번호 동안 고정) ◀─┤ 사람
                              └── 이상 ──→ fault    (이 번호 동안 고정) ◀─┘ 이상
 C 무응답 500 ms → 요청 폐기 (답 없음)
```

- **요청을 받기 전에 찍은 프레임은 근거로 쓰지 않는다.** "아까 CLEAR였다"를 재사용하지 않고 새로 본다.
- 설정: `config/node_a.yaml` `link.confirm_frames: 10`.

### ③ 판정 (`hub/aggregator.py`) — 위에서부터 먼저 맞는 것

"판정 표" 열의 ①~⑥은 시험 도구 `tools/fake_nodes.py`와 deploy/pi_d/README가 쓰는 번호다.


| 순서 | 판정 표 | 조건 | 판정 | confirm_id |
|---|---|---|---|---|
| 1 | ① | 어느 카메라든 사람 수 > 0, 또는 OCCUPIED, 또는 재확인 답이 occupied | OCCUPIED | 버림 |
| 2 | ② | 어느 카메라든 무응답 · FAULT · INIT · 왕복 시간 모름 · 근거가 1초보다 오래됨 | UNKNOWN | 버림 |
| 3 | ③ | 어느 카메라든 아직 CLEAR가 아님 (VERIFYING) | CHECKING (`A_verifying`) | 버림 |
| 4 | ④ | 모두 CLEAR + 신선 → confirm_id가 없으면 **새로 발급** | | 유지 |
| 4a | ⑥ | 어느 카메라든 재확인 답이 fault | UNKNOWN (`confirm_fault_A`) | 버림 |
| 4b | ⑤ | 모든 카메라가 이 번호에 empty | **EMPTY** (`confirmed`) | 유지 |
| 4c | ⑥ | 발급 후 3초 넘게 다 모이지 않음 | UNKNOWN (`confirm_timeout`) | 버림 → **다음 주기에 새로 발급** |
| 4d | ④ | 그 밖 | CHECKING (`confirming`) | 유지 |

- confirm_id는 조건이 한 번이라도 깨지면 버린다 → 다시 EMPTY가 되려면 처음부터 새 재확인.
- EMPTY가 된 뒤에도 카메라는 같은 번호에 대해 계속 확인한다. 사람이 보이면 그 번호의 답이 occupied로 바뀌어 즉시 OCCUPIED.
- 설정: `config/hub_c.yaml` `node_timeout_ms: 500`, `max_evidence_age_ms: 1000`, `confirm_timeout_s: 3.0`.

### ④ 출력 FSM (`ui/output_fsm.py`)

- 상태 결정은 위 대응표 그대로다. 자체로 갖는 것은 두 가지뿐이다:
  - OCCUPIED가 `occupied_block_s` 이상 이어지면 OCCUPIED_BLOCKED (지금은 끔, DEC-007 미정)
  - 음성 타이밍: 더 엄격해지면 즉시, 풀어지거나 같은 수준으로 바뀌면 마지막 음성에서 3초(`voice_gap_s`) 뒤
- 초록을 IDLE / CONFIRMED로 나누는 이력("사람을 봤는가")과 `confirmed_hold_s` 타이머도 ④가 가진다.
- 허가는 상태 이름·문구 설정과 상관없이 `verdict.kind == EMPTY and state in (IDLE, CONFIRMED)`로 코드에 고정 (`step()`).

### ⑤~⑧ 출력 Pi(D) 쪽 안전장치 — 모두 "빨강으로 떨어지기"

| 무엇이 멈추나 | 누가 잡나 | 얼마 만에 | 결과 |
|---|---|---|---|
| C가 멈춤 / C–D 연결 끊김 | ⑤ 화면 JS, ⑥ 출력 프로그램 | 1초 | 화면 빨강, 신호등 빨강, "확인할 수 없습니다" 1번 |
| D 출력 프로그램이 멈추거나 죽음 | ⑦ LED 내부 감시 · 실행기 `RedHold` (ESP32 구성이면 펌웨어 워치독) | 0.5초 | 신호등 빨강. **Pi D 자체가 멈추면 GPIO는 마지막 색이 남을 수 있다** (ARCHITECTURE §10 W9) |
| 화면 JS가 얼거나 그리기 예외 | ⑧ 키오스크 감시 · CSS 덮개 | 1.5~3초 | 빨간 대체 화면 → 다시 불러오기 |
| 규격 위반 메시지 (초록인데 EMPTY 아님 등) | ⑤·⑥ (`contract.py`와 같은 규칙) | 즉시 | 빨강 |

---

## 4. 한 사이클 따라가기: 차가 들어와 사람이 내리고 나갈 때까지

가정: 카메라 A·B, 320 입력 · Pi에서 약 7 FPS, 정상 네트워크. 시간은 대략값.

| 단계 | 일어나는 일 | ② 카메라 A·B | ②' 재확인 | ③ 판정 (사유) | ④ 출력 → 화면 · 신호등 · 음성 | 허가 |
|---|---|---|---|---|---|---|
| 0 | 승하차장이 비어 있음 (켜진 뒤 처음) | CLEAR · CLEAR | empty | EMPTY (`confirmed`) | **IDLE** → 초록 "대기 중입니다" | ✓ |
| 1 | **차가 들어옴** (운전자·동승자 탑승) | 사람이 보이는 프레임 1장 → OCCUPIED | 같은 번호에 occupied | OCCUPIED (`person_A`) — **약 0.6초 안** | OCCUPIED → 노랑 "차량 안에 사람이 있습니다" + 내부 확인, 음성 즉시 | ✗ |
| 2 | 차가 멈추고 **사람이 내림** | 계속 OCCUPIED (사람이 보임) | — | OCCUPIED | 그대로 | ✗ |
| 3 | **마지막 사람이 감시 구역을 벗어남** | 첫 깨끗한 프레임 → VERIFYING | — | CHECKING (`A_verifying`) | CHECKING → 노랑 "확인 중입니다" (음성은 3초 간격 뒤) | ✗ |
| 4 | 3초 + 10프레임 동안 사람 없음 | CLEAR · CLEAR | — | 모두 CLEAR → **새 confirm_id 발급**, CHECKING (`confirming`) | 노랑 그대로 | ✗ |
| 5 | C의 재확인 요청 도착 (≤ 0.2초 + 통신) | CLEAR | pending → 요청 뒤 10프레임 (7 FPS면 약 1.4초) → empty | 모두 empty → **EMPTY** (`confirmed`) | **CONFIRMED** → 초록 "확인이 끝났습니다", 음성 `confirmed` | **✓** |
| 6 | **문이 닫히고 설비가 운행** | CLEAR | empty 유지 | EMPTY 유지 | CONFIRMED 유지 (`confirmed_hold_s`를 주면 그 뒤 IDLE) | ✓ |
| 7 | 다음 차가 들어옴 | 사람 → OCCUPIED | occupied | OCCUPIED | 노랑 → 1단계부터 반복 | ✗ |

- 마지막 사람이 사라진 뒤 초록까지: **약 3 + 0.4 + 1.4 + 0.4 ≈ 5초** (7 FPS). 416 입력(약 4.6 FPS)이면 약 6초.
- 6단계 "문이 닫힘"과 차가 떠난 것은 **시스템이 모른다.** 문·설비 신호를 받는 입력이 없어서, 초록은 "지금 구역에 사람이 안 보인다"는 뜻일 뿐 "이 차의 검사가 끝났다"는 뜻이 아니다 (§5-5).

### 갈림길

| 상황 | 어디서 걸리나 | 결과 |
|---|---|---|
| 동승자(잠든 아이 등)가 남음 | ② 사람이 보이면 OCCUPIED에서 VERIFYING으로 못 감 | 노랑 "차량 안에 사람이 있습니다" 유지 |
| 재확인 중에 사람이 다시 보임 | ②' occupied (그 번호 고정) | 즉시 OCCUPIED, confirm_id 버림 → 다시 3단계부터 |
| 카메라 가림·너무 어두움 | ① → ② FAULT | UNKNOWN 빨강. 정상 5프레임 뒤 VERIFYING부터 다시 |
| 카메라 Pi 하나가 무응답 | `PeerTracker` 500 ms | UNKNOWN 빨강 (`B_timeout`) |
| **짙은 선팅으로 사람이 안 보임** | **아무 고리도 못 잡음** | **EMPTY 초록이 될 수 있음** (§5-4) |
| C가 멈춤 | ⑤·⑥ 1초 | D가 스스로 빨강 |
| D 출력 프로그램이 멈춤 | ⑦ 0.5초 | 신호등 빨강 (Pi D 전체가 멈추면 GPIO는 예외, W9) |

---

## 5. 점검 결과: 빈틈과 실수

| # | 무엇 | 왜 문제인가 | 근거 | 제안 | 우선 |
|---|---|---|---|---|---|
| 5-1 | **재확인 시간 초과 때 화면이 0.2초 빨강으로 깜빡이고 "확인할 수 없습니다" 음성이 3초마다 반복** | ③ 4c: 시간 초과 → UNKNOWN 한 주기 → 다음 주기에 새 번호로 다시 CHECKING. ④는 더 엄격해질 때 음성을 즉시 내므로 매번 "확인할 수 없습니다". 원인이 안 풀리면 약 3.2초 주기로 반복 | [EXPERIMENTS.md](EXPERIMENTS.md) **E-23** (EXP-010, 유실 20%에서 관찰, 미측정), `hub/aggregator.py:97-99`, `tests/hub/test_aggregator.py` `test_confirm_timeout_and_retry` (UNKNOWN 다음 주기 CHECKING을 확인하는 테스트). 출력 FSM과 이어 붙인 시뮬레이션에서 3.2초·6.4초에 빨강 1주기씩 확인 | 첫 시간 초과는 CHECKING 유지 + 새 번호로 재시도(사유 `confirm_retry`), **연속 2~3번 실패하면 UNKNOWN**. 노랑·빨강 모두 허가 없음이라 안전은 같다 | 높음 |
| 5-2 | **재확인 3초 안에 끝나려면 카메라가 약 3.5 FPS 이상이어야 함** | 요청 뒤 10프레임 + 보고·판정 주기(최대 0.4초) + 통신. 4.6 FPS(416)면 약 2.6초로 여유 0.3초, 프레임 1~2장만 밀려도 5-1이 난다. 2 FPS(640)는 항상 실패 | `config/node_a.yaml` `confirm_frames: 10`, `config/hub_c.yaml` `confirm_timeout_s: 3.0`, AI 레포 요약 문서의 Pi 4 FPS (320: 7.26, 416: 4.61, 640: 2.14) | 모델 입력 크기를 정할 때 이 조건을 같이 본다. 416을 쓰면 `confirm_frames`를 줄이거나(예: 6) `confirm_timeout_s`를 늘린다(예: 4초). 둘 다 "빈 차 확인이 덜 엄격해지는" 쪽이라 팀 결정 | 높음 |
| 5-3 | **RGB가 판정에 들어오면 화면이 "차량 안에 사람이 있습니다"라고 틀리게 말함** | ③은 카메라 역할을 구분하지 않는다. RGB가 차 밖 사람을 봐도 OCCUPIED → ④는 `reason`을 보지 않고 같은 문구 | `hub/aggregator.py` 순서 1, `ui/output_fsm.py` `DEFAULT_LOOKS[OCCUPIED]`. 지금 `config/hub_c.yaml`에는 A·B만 있어서 아직은 맞다. `tools/fake_hub.py`는 RGB를 판정에 넣은 장면을 쓴다 (규칙 미정, §9-1·§9-2) | 판정 종류는 나누지 않는다(차 밖 사람도 막아야 함). ④가 사유의 카메라 역할을 보고 문구만 고른다: 차 안 → "차량 안에 사람이 있습니다", 차 밖 → "차량 주변에 사람이 있습니다". RGB 규칙이 정해질 때 함께 | 중간 (RGB 연결 전 필수) |
| 5-4 | **선팅으로 사람이 안 보이면 초록이 될 수 있음** | 모든 고리가 "보이는 것"만 판단한다. 안 보이는 것을 UNKNOWN으로 보내는 고리가 없다 | 합성 데이터 v2 확인불가 사진 평가 (2026-11-30, yolov8n 320): 보이는 사람이 없는 사진의 장면 144개 중 **24개는 L·R 둘 다 "사람 없음"** (INT8이면 39개) | 판정 쪽에 "내부가 보이는가" 검사 추가 (창문 영역 밝기·대비, 또는 선팅 분류 모델) → 안 보이면 UNKNOWN + "유리창을 내려 주세요" (`open_window`). ARCHITECTURE §9-3 | **가장 큰 안전 과제** |
| 5-5 | **차 한 대 단위의 사이클이 없음** | 문 닫힘·차 진입을 모른다. 그래서 (a) 초록을 IDLE/CONFIRMED로 "사람을 봤는가"로만 나눌 수 있고 차가 떠난 것은 모름 (§2 참고. 안전에는 문제없음), (b) 차가 들어오는 동안 사람이 안 보이면(5-4) 바로 초록, (c) "검사 완료 후 문이 닫힐 때까지" 같은 규칙을 걸 곳이 없다 | ARCHITECTURE §9-6 | **구현됨 (DEC-012):** `hub/cycle.py` `CycleFSM` (STANDBY → INSPECTING → CONFIRMED), 입력은 RGB의 차 존재·퇴장 인원 (`config/hub_c_cycle.yaml`, 실기 `config/field/hub_c.yaml`). 문 닫힘 신호와 무한 미닫힘 복구는 아직 없음 | 실기 검증 필요 |
| 5-6 | C가 재시작하면 D가 첫 음성을 놓칠 수 있음 | ⑥ `VoiceSink`는 `voice.seq`가 **바뀔 때만** 재생하는데, C가 재시작하면 seq가 1부터 다시 시작한다. 재시작 전 마지막 값과 같으면 그 음성을 건너뛴다 | `ui/sinks.py:49-77` | **반영됨:** 다시 연결되면 `_last_seq`를 지운다 (`on_reconnect`, 화면 JS의 seq 처리와 같은 방식). C 재시작 없이 Wi-Fi만 끊겼다 붙어도 현재 음성을 한 번 더 말한다 | 낮음 |
| 5-7 | "확인 중"과 "재확인 중"이 구분되지 않아 팀이 헷갈림 | 의도된 설계지만 문서가 없었다 | §2 대응표 | 이 문서로 해결. 필요하면 디버그 화면에 사유를 한글로 표시 | 낮음 |

### 점검했지만 문제 없던 것

- **허가 경로가 하나뿐인가** — ④ `step()` 한 곳. D(⑤·⑥)와 `contract.py`도 "초록은 EMPTY일 때만, 허가는 초록+EMPTY일 때만"을 다시 검사한다.
- **재시작 구분** — 카메라·C 모두 boot ID로 재시작을 구분하고, confirm_id·Control seq는 부팅마다 임의 값에서 시작해 재시작 전 답을 새 답으로 오인하지 않는다. seq 상한은 2^53이라 넘칠 일이 없다.
- **멈춘 worker** — 보고 직전 `expire_decision`이 600 ms 넘은 판단을 FAULT로 바꾸고, 재확인 답도 fault로 바꾼다.
- **시계 차이** — 보드끼리 시각을 비교하지 않는다. 근거 나이 = 카메라가 잰 나이 + 왕복 시간 + C가 받은 뒤 지난 시간 (모두 각자 시계의 길이).

---

## 6. 정해야 할 것

1. 5-1 수정 (재확인 재시도) — 판정 로직 변경이라 테스트와 함께 PR
2. 5-2 모델 입력 크기와 `confirm_frames`·`confirm_timeout_s` (모델 비교 실험 결과와 함께)
3. 5-3 RGB 판정 규칙(§9-1·§9-2)과 차 안/밖 문구
4. 5-4 선팅 → UNKNOWN 기준 (§9-3)
5. 5-5 사이클 FSM과 문/설비 신호 입력
