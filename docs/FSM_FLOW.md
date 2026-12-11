# 검사 회차와 상태 기계(FSM)

- 갱신: 2026-12-11 (확인 불가 = 차단 복원. 최종 발표 시점은 태그 `v1.0-demo`: 위저드 7단계, 경고 무조작 유지 2026-12-09)
- 관련: [DECISIONS.md](../DECISIONS.md) DEC-007·008·013·014, [UI_SCREEN.md](UI_SCREEN.md), [COMM_PROTOCOL.md](COMM_PROTOCOL.md), [SCENARIOS.md](SCENARIOS.md)

> ⚠️ **안전 원칙은 "확인 불가 = 차단"입니다.** 카메라 고장·무응답·시간 초과는 미검출로 보지 않고, 사람 감지와 같은 경고(`WARNING`)·재검사 흐름을 탑니다. 카메라 한 대만 확인하지 못해도 마찬가지입니다. 발표 시연 버전([`v1.0-demo`](https://github.com/Hyundai-AI/parking-occupant-detection/tree/v1.0-demo))은 현장 실측 테스트(2026-12-05)에서 Wi-Fi 때문에 확인 불가가 잦아 이를 SAFE로 처리했고, 발표 뒤(2026-12-11) 되돌렸습니다. ([아래 설명](#확인-불가--warning-2026-12-11-시연용-예외-되돌림))

## 최종 흐름 (1204 최종 state)

현장 설정 `config/field/hub_c.yaml`은 터치 위저드(`hub/wizard.py` `WizardFSM`)를 켠다. 단계는 7개다 (2026-12-08: 하차 확인 질문 `Q1`을 `WARNING`에 합침).

![멈춰 시스템의 동작 방식](../picture/final_state_flow.png)

그림의 '미검출' 갈래는 **모든 카메라가 정상으로 답하고 3초 동안 사람을 보지 않은 경우만**이다. 확인 불가(카메라 고장·무응답·시간 초과)는 '1회 이상 검출'과 같은 쪽(`WARNING`, 2차면 `ALERT`)으로 간다. 문구만 다르다([아래](#확인-불가--warning-2026-12-11-시연용-예외-되돌림)).

| 단계 | 화면 | LED | 음성 | 다음 |
|---|---|---|---|---|
| `STANDBY` | 로고 대기 화면. 터치 1 뒤에는 같은 단계에서 인사 안내 ("안녕하세요. 멈춰 솔루션입니다") | 끔 | 터치 1 뒤 `welcome` | 터치 2 → `ANALYZING` · 인사 안내 무조작 30초 → 로고 화면 |
| `ANALYZING` | 잔류인원 감지 AI 분석중입니다 | 노랑 | `analysis` | 최소 3초 뒤 결과, 답이 덜 모이면 최대 8초 (조명 Pi 조명 켜짐 응답이 10초 없으면 분석 없이 `STANDBY` + 점검 배너) |
| `SAFE` | 왼쪽: 사람이 감지되지 않았습니다! 승강기 이용이 가능합니다! · 오른쪽: 큰 [차량 번호 입력] | 초록 | `safe` (1차·2차 같은 음성) | [차량 번호 입력] → `INBOUND` (저절로 넘어가지 않음, 30초 무조작 → `STANDBY`) |
| `INBOUND` | 차량 번호 입력 → {번호} 입고를 진행합니다 | 초록 (번호 입력 뒤에만 허가) | `inbound_car_num` → `inbound` | `STANDBY` |
| `WARNING` | **경고!** 차량 내에 사람이 탐지되었습니다! / 2회 검출 시, 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요. + 감지 사진 + [하차했습니다]. 확인 불가면 **경고!** 차량 내부를 확인할 수 없습니다! / 다시 확인되지 않으면 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요. (사진 없음) | 빨강 | `warning` | 하차했습니다 → 2차 `ANALYZING` (무조작이어도 대기로 돌아가지 않음, 2026-12-09) |
| `ALERT` | 관리자 호출중입니다. 차량 근처에 대기해주세요 | 빨강 | `manager` (경고음 + "관리자 호출하겠습니다") | 5초와 음성 길이 중 긴 시간(약 5.4초) → `MANAGER` |
| `MANAGER` | 관리자 호출 완료 | 빨강 | 없음 (화면만 바뀜) | 5초 → `STANDBY` |

- **인사 안내는 별도 단계가 아니다.** STANDBY 안에서 `reason`으로 나눈다: `standby` = 로고 화면(노드 휴면), `welcome` = 인사 안내(노드 기동). 노드는 터치 1에 깨어나 인사를 읽는 동안 준비된다.
- **검사 1회 = 3초.** 터치 2(또는 "하차했습니다") 뒤 조명 안정 0.5초(`light_settle_s`)를 기다리고, 그때부터 3초(`analysis_s`)를 다 채운 뒤 결과를 낸다. 3초 안에 한 번이라도 사람을 보면 검출이다. 응답하지 않는 카메라가 있으면 `confirm_timeout_s`(현장 8초)까지 기다린다.
- **관리자 호출은 시연용이다.** 실제 알림·기록이 없고 C 로그에도 남기지 않는다(DEC-014). 화면 위 **"관리자 호출" 버튼**(내부 이름 `sos`)은 안전 버튼이라 대기 로고 화면을 포함한 어느 화면에서든 맨 위에 보이고, 누르면 확인 창 없이 바로 `ALERT`로 간다(2026-12-08).
- **허가**(`signal.permit`)는 `INBOUND`에서 차량 번호를 입력한 뒤(`reason` `inbound_go`)에만 참이다. 대기 화면 복귀는 입고 허용이 아니다. 처음으로 돌아가면 검사 차수와 결과를 지운다.
- 적외선 조명(`light_on`)은 `ANALYZING`에서만 켠다(2026-12-07). C가 조명 Pi에 HTTP로 켬을 보내고, 켜졌다는 응답을 받은 뒤 0.5초 뒤 분석을 시작한다. 결과가 나오면 끈다. 10초 안에 응답이 없으면 분석하지 않고 `STANDBY`(`light_failed`, D 대기 화면 점검 배너)로 돌아간다. 장치 연동은 `hub/light.py`, 규격은 COMM_PROTOCOL §9.6.

### 확인 불가 → WARNING (2026-12-11, 시연용 예외 되돌림)

**원칙은 차단이다.** 1204 최종 state는 **"모든 필수 카메라의 정상 분석 결과가 있어야 미검출"**이다. 발표 시연 버전([`v1.0-demo`](https://github.com/Hyundai-AI/parking-occupant-detection/tree/v1.0-demo))은 현장 실측 테스트(2026-12-05)에서 Wi-Fi 때문에 확인 불가가 너무 잦아, 시연 흐름을 끝까지 보려고 확인 불가를 SAFE로 처리했다. 발표 뒤 그 처리를 지우고 최종 state대로 되돌렸다.

| 경우 | 지금 (`hub/wizard.py`) | `v1.0-demo` (시연용) |
|---|---|---|
| 모든 카메라 정상 + 3초 동안 0회 검출 | SAFE (`confirmed`) | 같음 |
| 일부 카메라 고장·무응답 + 나머지 0회 검출 | WARNING 확인 불가 (`confirm_fault_<카메라>` · `confirm_timeout`) | SAFE (`confirmed_without_<카메라>`) |
| 모든 카메라 고장·무응답 | WARNING 확인 불가 | SAFE (`confirmed_without_A_B`) |
| 한 대라도 사람 검출 | WARNING / ALERT | 같음 (사람 검출이 항상 우선) |
| 2차 분석에서 감지 또는 확인 불가 | ALERT (감지와 확인 불가를 같은 횟수로 센다) | 감지만 ALERT, 확인 불가는 SAFE |

- 화면: 사람 감지 경고와 같은 단계(`WARNING`)·빨강·`warning` 음성·[하차했습니다]를 쓰고 문구만 다르다: "**경고!** 차량 내부를 확인할 수 없습니다! / 다시 확인되지 않으면 관리자가 호출됩니다. 모든 인원이 하차한 뒤에 버튼을 눌러주세요." (`ui/output_fsm.py` `UNKNOWN_WARNING_LOOK`, 판정 종류 `UNKNOWN`으로 가른다). 감지 사진은 없다. 아래 안내 줄은 "확인 불가: <카메라> · 경고 n/m회".
- 위 그림(발표 자료)은 바꾸지 않았다: '미검출'은 모든 카메라가 정상일 때만이므로, 확인 불가는 그림의 '1회 이상 검출' 쪽과 같은 흐름이다.
- 남은 과제(가용성): 현장 Wi-Fi에서는 확인 불가가 잦아 빈 차도 경고가 자주 날 수 있다. 유선 연결·Wi-Fi 절전 끄기 등 통신 개선이 운영 전 과제다([EXP-012](EXPERIMENTS.md), [COMM_PROTOCOL §3](COMM_PROTOCOL.md#3-wi-fi-운용-규칙-제안)).

## 위저드 아래의 상태 기계 사슬

아래 §0~1은 위저드 아래에서 함께 도는 상태 기계(카메라 판단, 재확인 응답, 판정, 출력, D 안전장치)와 위저드를 끈 자동 모드(`config/hub_c.yaml`)를 다룬다.

---

### 0. 요약

상태 기계는 2개가 아니라 **사슬처럼 이어진 여러 개**다. 앞 고리의 출력이 다음 고리의 입력이 되고, 모든 고리가 같은 원칙을 지킨다.

> **막는 쪽(사람 있음·확인 불가)으로는 즉시, 푸는 쪽(비었음)으로는 확인을 거쳐 천천히.**
> 어느 고리든 의심스러우면(끊김·오래됨·규격 위반) 막는 쪽으로 간다.

```
 카메라 Pi (A·B)                         판정 Pi (C)                                  출력 Pi (D)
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
| — | 판단 만료 | A·B | `node/pipeline.py:76` `expire_decision`, `:117` `expired_confirm` | — | 보고 직전에 판단이 `max_decision_age_ms`(기본 600 ms, 현장 1200 ms)보다 오래됐으면 FAULT로 바꿔 보낸다 (worker가 멈춘 경우) |
| — | 수신 신선도 | A·B·C | `common/peer.py:45` `PeerTracker` | 응답 / 무응답 (기본 500 ms, 현장 2500 ms) · boot·seq | 상대가 살아 있는지, 메시지가 순서대로인지. 재시작(boot 변경)도 여기서 구분 |
| ③ | **판정 (안전 코어)** | C | `hub/aggregator.py:47` `Aggregator`, `:75` `step` | EMPTY · OCCUPIED · CHECKING · UNKNOWN (+ 사유) · confirm_id | 카메라 보고를 모아 "지금 사람이 없는가" 최종 안전 판정. 재확인 번호 발급·폐기 |
| ③' | **상위 사이클 FSM** (선택, DEC-012. RGB 필요 → 현장 미사용) | C | `hub/cycle.py:90` `CycleFSM.step` | STANDBY · INSPECTING · CONFIRMED | 검사 전·중·후의 선을 긋고, 진입 후 새로 발급된 `confirm_id`의 `EMPTY`와 RGB 순(net) 퇴장 인원(`exit_total - enter_total`)을 AND로 교차검증. `CONFIRMED` 뒤 재탑승(`enter_total` 증가) 시 재검사. 미달 시 `CHECKING`/`UNKNOWN`으로 강등(절대 상향 안 함) |
| ④ | **출력 FSM** | C | `ui/output_fsm.py:195` `OutputFsm` | STARTING · IDLE · CONFIRMED · CHECKING · OCCUPIED · OCCUPIED_BLOCKED · UNKNOWN · SHUTDOWN | 판정(+ 사이클) → 화면 문구·색·요청 행동·음성·허가. `CycleFSM` 활성 시 `_seen_person` 추측을 쓰지 않음 |
| ⑤ | 화면 수신 | D (화면 실행기가 띄운 웹 화면) | `web/screen/app.js` `createReceiver` | 연결 중 · 정상 · 끊김 · 버전 불일치 · 잘못된 메시지 | 받은 그대로 그림. 1초 무수신·규격 위반이면 빨강 |
| ⑥ | 출력 프로그램 수신 | D (Python) | `ui/receiver.py:14` `StateReceiver`, `ui/sinks.py:11` `VoiceSink` | 같음 + 음성 seq | 1초 초과 무수신 또는 규격 오류면 빨강 + `link_lost` 음성 요청 1회 |
| ⑦ | 신호등 | D | **GPIO LED** `ui/gpio_led.py` `LedSink` (+ `deploy/pi_d/output_runner.py` `RedHold`) | 빨강 · 노랑 · 초록 | 내부 감시가 500 ms 초과 무갱신을 확인하면 빨강. 출력 자식이 종료되면 실행기가 감지하고 빨강 유지를 시도한다 |
| W | 터치 위저드 | C | `hub/wizard.py` `WizardFSM` | STANDBY · ANALYZING · SAFE · INBOUND · WARNING · ALERT · MANAGER | 현장 흐름. 위 "최종 흐름" |
| ⑧ | 화면 멈춤 감시 | D | `deploy/pi_d/app_kiosk.py:172` `_watchdog`, `web/screen/app.js:322` `beat` | 정상 / 대체 빨간 화면 | 화면 JS가 얼거나 그리기를 멈추면 빨강 + 다시 불러오기 |

RGB 추적기(`node/exit_tracker.py`)는 부팅 이후 누적 퇴장·재진입 카운터를 보고한다. 위저드를 끈 DEC-012 사이클(`config/hub_c_cycle.yaml`)이 이 값을 쓴다. 현장 구성에는 RGB Pi가 없다(2026-12-07 제외).
