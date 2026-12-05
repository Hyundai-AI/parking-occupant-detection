# 코드 상태 정리: psafe · psafe_v2 · psafe_v3

- 기준: 2026-12-04, `main` `8fcd80c`(PR #48 진입 확인 머지) + Coral·ESP32 제거(`chore/remove-coral-esp32`)
- 상태 기계 상세: [FSM_FLOW.md](FSM_FLOW.md) · 흐름과 예외: [SCENARIOS.md](SCENARIOS.md) · 통신: [COMM_PROTOCOL.md](COMM_PROTOCOL.md)

## 1. 한눈에 보기

| 모듈 | 하는 일 | 어느 보드 | 실행 | 판정에 쓰나 |
|---|---|---|---|---|
| `src/psafe/` (핵심) | 실시간 사람 감지, C의 판정·위저드, 출력(화면·음성·LED), RGB 하차 계수 | A·B·RGB·C·D 전부 | `python -m psafe --config …` | **예** (안전 판정은 여기서만) |
| `src/psafe_v2/` | 측면 카메라의 하차 장면 녹화 → 8장 선별 → YOLO → 측면 인원·사진을 C로 | A·B | `python -m psafe_v2 --config config/field/node_a.yaml` | 아니오 (화면 참고용) |
| `src/psafe_v3/` | 진입 확인: 창문을 내리게 해서 탑승 인원 N을 세고, RGB 하차 인원 M과 비교 | C | `python -m psafe_v3 --config config/field/hub_c.yaml` | **예** (N ≠ M이면 통과하지 않음) |

의존 방향: `psafe_v2`·`psafe_v3` → `psafe` (반대 방향 import 없음). 핵심에는 기본값이 "아무것도 안 함"인 확장 훅만 있다.

```
 측면 A·B (psafe_v2)            RGB (psafe)                  C (psafe 또는 psafe_v3)                D (psafe ui + 키오스크)
 ┌──────────────────────┐      ┌──────────────────┐       ┌───────────────────────────────┐      ┌──────────────────┐
 │ 실시간 감지 (psafe)     │      │ 실시간 감지         │ UDP   │ 판정(Aggregator)                │ SSE  │ 화면 JS           │
 │  + 하차 장면 녹화        │ UDP  │  + 하차 계수        │──────▶│ 위저드(WizardFSM) + 조명(예정)    │─────▶│ 음성 · GPIO LED   │
 │  + 터치 때 8장 분석      │─────▶│  (대기 중에도 추론) │       │ RGB 하차 인원 M (ExitCounter)    │      └──────────────────┘
 │ HTTP: 측면 인원·사진 ───┼──────┼──────────────────┼──────▶│ 측면 인원 (RecapStore)            │
 └──────────────────────┘      └──────────────────┘       │ [v3] 진입 확인 N, N = M 관문       │
                                                           └───────────────────────────────┘
```

## 2. psafe (핵심)

| 영역 | 내용 | 주요 파일 |
|---|---|---|
| `node/` | 카메라 입력(picamera2·웹캠·영상), YOLO ONNX 검출, 화면 상태 검사, 카메라 판단 FSM, 검사 응답, RGB 하차 추적(`exit_tracker`), 탐지 근거 사진 업로드 | `sources/`, `detectors/yolo_onnx.py`, `fsm.py`, `confirm.py`, `exit_tracker.py`, `evidence.py`, `threaded_runner.py` |
| `hub/` | 판정, 터치 위저드(2026-12-04 흐름), ESP32 조명 자리(`light.py`), RGB 하차 인원, 측면 인원 보관, 근거 사진 보관, DEC-012 사이클(위저드 끈 모드) | `aggregator.py`, `wizard.py`, `exit_count.py`, `recap.py`, `evidence.py`, `cycle.py`, `runner.py`, `extension.py` |
| `ui/` | C: 출력 FSM·상태 서버(HTTP/SSE). D: 상태 수신, 음성, GPIO LED | `output_fsm.py`, `state_server.py`, `contract.py`, `client.py`, `gpio_led.py`, `sinks.py` |
| `common/` | 메시지·패킷·설정·시계·전송·등록부 | `messages.py`, `verdict.py`, `peer.py`, `transport.py` |

- **검출기:** ONNX(`yolo_onnx`) 하나. 현장 모델은 팀 사람 모델 640×256. Coral(TFLite)은 12/04 제거.
- **신호등:** Pi D GPIO LED(`led`) 하나. ESP32는 12/04 제거.
- **노드 휴면:** A·B는 대기 화면(STANDBY) 동안 추론을 쉰다(`link.rest_on_standby: true`, 기본). RGB는 하차를 세야 해서 대기 중에도 추론한다(`config/field/node_rgb.yaml` `rest_on_standby: false`).
- **확장 훅** (`hub/extension.py`, 기본 None): `Hub.extension`(`on_tick`·`wake`·`decorate`), `WizardFSM.pass_gate`, `ExitCounter.since_override`, `Hub.exit_count_now`. v3가 이 훅으로 붙는다.
- **표시 전용 값:** `wizard.exit_count`(RGB 하차 M), `wizard.recap`(측면 인원·사진), `wizard.exit_gap`(측면 > 하차일 때 차이). v3를 켜지 않으면 판정·허가에 쓰지 않는다.

## 3. psafe_v2 (하차 장면 녹화·분석)

`python -m psafe_v2`는 psafe 노드와 같은 실행기를 쓰고, 카메라 소스만 `RecordingSource`로 감싼다(`node.py` `attach_recording`). psafe 노드 코드는 수정하지 않았다.

```
대기 화면 동안: 프레임 → 움직임 판정(MotionGate) → 움직이면 JPEG로 RAM 버퍼에 저장 (최대 15 fps, 120 s)
화면 터치(FIRST) · 검사 요청(SECOND) → 버퍼 동결 → 8장 선별(시간 4칸 × 2장, 선명도·움직임) → YOLO 640
  → 최소 인원 + 사람 사진 3장 → C로 업로드 (POST /api/recap/<boot>/<session>/<node>)
대기 화면 복귀 → 버퍼·결과 삭제
```

| 항목 | 값 / 위치 |
|---|---|
| 설정 | `config/v2/recording.yaml` (`motion_threshold: 2.0`, `max_fps: 15`, `window_s: 120`, `select_k: 8`, `threads: 1`, `upload: true`, `freeze_needs_session: true`) |
| 동결 신호 | `recording/trigger.py` `FreezeTrigger` (C의 `Control.active`·`session`·검사 요청 변화만 본다. 새 메시지 없음) |
| 분석 | `analysis/select.py`(선별), `analyze.py`(최소 인원·사진), `handler.py`(동결 → 분석 → 업로드) |
| 개인정보 | 기본은 RAM만 사용. `--dump-dir`(현장 시험)일 때만 디스크에 저장 |
| 실행 | `deploy/run.sh a\|b`가 기본으로 psafe_v2를 띄운다. 끄려면 `PSAFE_NO_V2=1 deploy/run.sh a` |
| 오프라인 시험 | `python -m psafe_v2.lab` (녹화 영상으로 선별·분석 재현, 디버그 팩) |
| 테스트 | `tests/psafe_v2/` 7개 파일 |

알려진 한계:
- **분석은 터치 순간 시작한다.** Pi 4에서 8장 × 약 0.5초 = 약 4초. 같은 순간 실시간 YOLO도 깨어나 CPU를 나눠 쓴다. "하차 움직임이 끝나면 바로 분석"(선행 분석)은 논의만 하고 구현하지 않았다.
- 측면 인원은 "문이 열릴 때 **보인** 최소 인원"이다. 내린 수가 아니고, 닫힌 짙은 선팅 너머 뒷좌석은 보지 못한다.
- 움직임 판정은 화면 전체 평균이라 화면 밖 통로의 행인·조명 변화로도 녹화가 시작될 수 있다(ROI 없음).

## 4. psafe_v3 (진입 확인)

`python -m psafe_v3`는 C(Hub)를 만들고 `EntryExtension`을 확장 훅에 붙인다(`extension.py` `attach`). 위저드(`hub.wizard.enabled`)와 RGB 하차 계수(`hub.wizard.exit_nodes`)가 켜져 있어야 시작한다.

```
입구 문 열림 → 5 s 뒤 음성 "창문을 모두 내려 주세요" → 창문 열림 신호 → A·B를 깨워 1 + 3 s 동안 센다
  → N = A + B (0명이면 미확인) → 음성 "확인되었습니다. 창문을 올리고 … 내려 주세요"
사람들이 내림: RGB가 문 열린 시각부터 하차 M을 센다
화면 터치 → Q1 → 검사: 모든 노드 empty여도 N 모름 / M 모름 / N ≠ M이면 WARN_UNKNOWN(사유) → 재검사 → 3회면 관리자
```

| 항목 | 값 / 위치 |
|---|---|
| 상태 기계 | `entry.py` `EntryFSM`: IDLE → ARRIVED → PROMPT → COUNTING → COUNTED / UNVERIFIED ([FSM_FLOW.md](FSM_FLOW.md#v3-진입-확인-entryfsm)) |
| 통과 관문 | `extension.py` `EntryExtension.gate` → 사유 `occupants_unverified` · `exit_count_unknown` · `occupant_mismatch` |
| 입력 | 입구 문·창문 0/1을 **주입**받는다: `POST http://<C>:8090/api/input/door`, `…/window` 또는 `python -m psafe_v3.inject door 1`. 실제 장비 연동은 없음 |
| 설정 | `config/v3/entry.yaml` (`arrive_delay_s: 5`, `reprompt_s: 10`, `giveup_s: 20`, `window_mode: signal`, `settle_s: 1`, `count_s: 3`, `fusion: sum`, `count_nodes: [A, B]`) |
| v2와의 관계 | N을 세려고 A·B를 깨울 때는 세션 번호 없이 깨운다. v2는 `freeze_needs_session: true`라서 이를 터치로 보지 않는다(동결·분석이 세는 3초의 CPU를 쓰지 않음) |
| 화면 필드 | `wizard.occupant_count`(N), `wizard.entry`(진입 단계), `wizard.announce`(안내 음성). 값이 있을 때만 JSON에 들어간다 |
| 테스트 | `tests/psafe_v3/test_entry.py`, `test_flow.py`, `tests/hub/test_extension_hooks.py` |

알려진 한계:
- **현장 실행 스크립트에 아직 연결되지 않았다.** `deploy/run.sh c`는 `python -m psafe`를 띄운다. v3를 쓰려면 C에서 `python -m psafe_v3 --config config/field/hub_c.yaml`로 직접 실행한다.
- 문·창문 신호는 사람이 주입한 값을 그대로 믿는다. 창문을 내린 척하면 막을 수 없다.
- `fusion: sum`은 A·B가 같은 사람을 보면 N이 커져 통과하지 못한다(불편하지만 안전 쪽). 좌석 기준 합치기는 12/05 데이터로 정한다.
- 타이밍 값은 모두 잠정치이며 12/05 현장에서 실측한다.

## 5. 기본값과 현장 설정

| 기능 | 코드 기본값 | 현장 설정 | 설정 위치 |
|---|---|---|---|
| 터치 위저드 (2026-12-04 흐름) | 꺼짐 | 켜짐 (분석 3초, 재시도 2회, 무조작 30초) | `config/field/hub_c.yaml` `hub.wizard.enabled`·`analysis_s`·`max_retries`·`input_timeout_s` 등 |
| ESP32 조명 | 없음 (`NoLight`) | 없음 (HTTP 구현 예정) | `src/psafe/hub/light.py` |
| RGB 하차 인원 M | 꺼짐 | 켜짐 (RGB, 120 s) | `hub.wizard.exit_nodes`·`exit_window_s`, `config/field/node_rgb.yaml` `exit_tracker` |
| 측면 인원 수신 | 꺼짐 | 켜짐 | `hub.recap.enabled` |
| 하차 장면 녹화·분석 | (psafe_v2로 실행할 때만) | A·B 켜짐 | `deploy/run.sh`, `config/v2/recording.yaml` |
| 진입 확인 N = M | (psafe_v3로 실행할 때만) | **직접 실행해야 함** | `config/v3/entry.yaml` |

## 6. 테스트

```bash
PYTHONPATH=src python -m pytest -q        # 2026-12-04: 817 passed, 5 skipped (실시간 시험 10개는 -m slow)
```
