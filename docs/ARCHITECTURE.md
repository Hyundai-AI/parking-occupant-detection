# ExitGuard 시스템 구조 (ARCHITECTURE)

- 작성: 2026-11-26 · 갱신: 2026-12-01
- 대상: 팀원 전체. 코드를 몰라도 읽을 수 있게 썼습니다.
- 관련: [`DECISIONS.md`](../DECISIONS.md) DEC-005(보드 구성), DEC-007(상태 표시·운행 제어), DEC-013(검사 회차)

> **한 줄 요약**
> 카메라 Pi는 검출 결과를 보고하고, C는 위저드 검사와 판정을 맡으며, D는 화면·음성·신호등을 출력하고 이용자 입력을 전달합니다. [SCENARIOS.md](SCENARIOS.md)

---

## 1. 전체 구성: Pi 5대

```
 [Pi A·B] NoIR 차량 내부 ◀── UDP ──▶ [Pi C] 판정 ── HTTP SSE ──▶ [Pi D] 화면·음성·신호등
                                     [Pi C]      ◀─ HTTP POST ── [Pi D] 위저드 버튼
 [Pi RGB] 외부 사람 감지      ◀── UDP ──▶ [Pi C]
```

| 보드 | 카메라 | 하는 일 | 연결 | 설정 파일 |
|---|---|---|---|---|
| Pi A | NoIR | 차량 내부 인원 감지 → C에 보고 | Wi-Fi | `config/field/node_a.yaml` |
| Pi B | NoIR | 차량 내부 인원 감지 → C에 보고 | Wi-Fi | `config/field/node_b.yaml` |
| Pi RGB | RGB | 외부·출입문 쪽 사람 감지 → C에 보고. 현장 위저드에서 필수 검사 노드로 참여. 역할 최종 확정은 팀 결정 | Wi-Fi | `config/field/node_rgb.yaml` |
| Pi C | 없음 | 위저드 단계 관리, 검사 결과 종합, SSE 상태 제공 | Wi-Fi | `config/field/hub_c.yaml` |
| Pi D | 없음 | C 상태를 화면·음성·신호등으로 출력하고 이용자 입력 전달 | 미정 | `deploy/pi_d/app_kiosk.py` |

- **5대 모두 같은 코드를 씁니다.** 각 보드가 무슨 일을 할지는 실행할 때 주는 **설정 파일**로 정하고, 설치는 역할에 필요한 것만 합니다(§7). 현장 실행 전에 `config/field/`의 IP 자리표시자를 채웁니다. 루트 `config/`의 A·B·C 설정은 로컬 시험용입니다.
  ```
  python -m psafe --config config/field/node_a.yaml    # Pi A (Pi B·RGB는 위 표의 설정 사용)
  python -m psafe --config config/field/hub_c.yaml     # Pi C
  python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080  # Pi D
  ```
  현장에서는 위를 한 번에 하는 `deploy/run.sh <a|b|rgb|c|d>`를 쓴다(코드 받기 → 카메라 설정의 C 주소 채우기 → 가상환경 찾기 → 실행). 보드마다 한 번 `deploy/run.sh <역할> --install`로 별칭을 등록하면 이후에는 `psafe`만 친다. C 주소는 `PSAFE_C_IP`(기본 192.168.20.42), 가상환경은 `PSAFE_VENV`로 바꾼다.
- 카메라 Pi ↔ C는 UDP로 보고와 제어 메시지(JSON, **프로토콜 v4, 최대 640 B**)를 주고받습니다. 이전 버전 메시지는 `bad_version`으로 거부되므로 5대를 같은 커밋으로 업데이트합니다(§7.2).
- C → D는 HTTP(SSE)로 "보여 줄 상태"를 보냅니다(§5, [UI_SCREEN.md](UI_SCREEN.md)).
- A·B·RGB·C는 같은 Wi-Fi에 연결합니다. D의 고정 설치 연결 방식은 미정입니다. D → C의 위저드 요청은 HTTP POST를 씁니다(§5).
- 카메라 Pi와 C가 모두 무선이므로 **모든 보고가 Wi-Fi 구간을 지나고, 차 안 카메라(A·B) 보고도 예외가 아닙니다.** 보고 하나가 공유기를 거쳐 무선 구간을 두 번 지나므로 지연과 끊김이 더 커질 수 있습니다. [실험(EXP-012)](EXPERIMENTS.md)에서 Wi-Fi는 지연 기준을 통과하지 못했습니다(수신 공백 최대 약 400 ms, 무응답 기준 500 ms). 보고가 늦으면 안전한 쪽(확인 불가)으로 가지만, 너무 자주 그러면 빈 차도 막힙니다. 대응은 §9에서 정합니다.

---

## 2. 지켜야 할 원칙 3가지

1. **막는 건 빠르게, 푸는 건 느리게.**
   검사 중 한 카메라라도 사람을 확인하면 차단합니다. 통과에는 모든 카메라의 유효한 빈 차량 응답이 필요합니다.
2. **모르면 막는다.**
   이 검사에서 유효한 빈 차량 응답을 아직 받은 적 없는 노드는 통과를 막습니다. C가 저장한 `empty`는 그 노드가 계속 살아 있고(같은 `boot`) 지금도 `empty`라고 보고할 때만 통과 근거가 됩니다. 무응답·재부팅·`pending` 복귀가 보이면 버리고 새 답을 기다립니다. 창문 국소 선팅·가림의 가시성 판별은 구현 전입니다(SCENARIOS E2·E4·E10).
3. **각자 자기 일만 한다.**
   카메라 Pi는 결과를 보고하고 C가 판정합니다. D는 C의 상태를 출력하고 이용자 입력을 전달합니다.

---

## 3. 카메라 Pi 파이프라인 (현재 구현)

```
 Source ──▶ Health ──▶ Detector ──▶ FSM ──▶ Link
 (영상 받기)  (카메라 상태)  (YOLO 검출)  (내 판단)  (C로 보내기)
```

| 단계 | 하는 일 | 코드 위치 |
|---|---|---|
| Source | 카메라에서 프레임을 가져옴 | `node/sources/` |
| Health | 빈 프레임·밝기·화면 정지 등을 검사. 기준 위반 시 추론을 건너뛰고 FAULT. 차량 내부 가시성 기준은 미확정 | `node/health.py` |
| Detector | YOLO로 사람을 찾음 (ONNX, TFLite/Coral) | `node/detectors/` |
| FSM | 위 결과를 모아 "내 판단" 상태를 정함 | `node/fsm.py` |
| Link | 판단을 C로 보내고, C의 요청을 받음 | `node/link.py` (메시지 형식은 `common/`) |

각 단계는 **부품처럼 갈아 끼울 수 있습니다.** 모델을 바꿔도 Detector만, 카메라를 바꿔도 Source만 바꾸면 됩니다.

### 카메라 Pi의 판단 상태 (FSM)

| 상태 | 뜻 | 언제 |
|---|---|---|
| `INIT` | 시작 중 | 켜진 직후 |
| `OCCUPIED` | 사람 있음 | 사람이 **1프레임만** 보여도 즉시 |
| `VERIFYING` | 사람은 안 보이지만 확인 중 | 사람이 사라진 직후, 장애에서 복구된 직후 |
| `CLEAR` | 내 카메라로는 비었음 | T초 동안, 최소 N프레임 연속으로 사람이 없을 때만 |
| `FAULT` | 내 카메라로는 확인 불가 | 프레임 끊김, 화면 이상, 모델 오류 |

`FAULT`에서 복구되면 바로 `CLEAR`로 가지 않고 `VERIFYING`부터 다시 시작합니다.

---

## 4. 판정 Pi(C)의 안전 판정 (현재 구현)

```
 보고 받기 ──▶ 신선도 검사 ──▶ 종합 ──▶ 최종 판정 ──▶ 출력들
```

아래는 `config/hub_c.yaml`의 A·B 자동 재확인 설정입니다. 현장 위저드는 같은 UDP 보고 경로에서 §6의 1회 검사 흐름을 사용합니다. C는 세 가지를 확인합니다.

1. **연락이 끊긴 보드가 있나?** 카메라 Pi는 200 ms마다 보고합니다. 마지막 보고 후 **500 ms를 넘기면** 그 보드를 무응답으로 처리합니다.
2. **근거가 오래됐나?** 사람 감지를 먼저 봅니다. `CLEAR` 노드는 RTT와 근거 나이를 모두 알아야 하고, 근거 나이 상한은 1초입니다. 현장 위저드에서는 `empty`를 저장할 때만 RTT와 근거 나이를 검사합니다.
3. **재확인(CONFIRM)은 끝났나?** 노드는 요청 뒤 찍은 프레임으로 답합니다. 요청 뒤 발생한 프레임 없는 장애도 `fault`로 보고합니다. C는 판정 틱에서 답을 먼저 평가하고, 유효 답이 부족한 채 3초를 넘기면 `confirm_timeout`으로 처리합니다.

> 근거 나이는 노드가 보고한 나이, C에서 계산한 RTT, 수신 후 경과 시간을 더해 판단합니다. 보드 간 절대 시각은 비교하지 않습니다.

### 최종 판정 4가지

| 판정 | 뜻 | 조건 |
|---|---|---|
| `OCCUPIED` | 사람 있음 | 어느 한 카메라라도 사람을 봄 (합산하지 않음) |
| `UNKNOWN` | 확인 불가 | 어느 하나라도 무응답, 카메라 이상, 근거가 오래됨, 확인 실패 |
| `CHECKING` | 확인 중 | 사람은 안 보이지만 아직 확정 전 |
| `EMPTY` | 비었음 | 모두가 신선한 근거로 비었다고 하고, CONFIRM까지 통과 |

코드 위치: `hub/`(C 실행, 종합), `common/verdict.py`(판정 종류), `node/confirm.py`(카메라 Pi 쪽 재확인 응답).

---

## 5. 출력과 이용자 입력

```
 [Pi C]                                   [Pi D] 출력 Pi
 최종 판정 ─▶ 출력 상태 서버 ──HTTP(SSE)──┬─▶ 화면 (JS) ─▶ 터치스크린
              (보여 줄 내용 결정)           └─▶ 출력 프로그램 (Python) ─┬─▶ 스피커
                                                                      └─▶ 신호등 (GPIO LED / ESP32)
```

- C의 출력 상태 서버는 판정을 받는 출력 하나(`VerdictOutput`)입니다. 틀은 `common/output_api.py`에, 구현체는 `ui/`에 있습니다. 새 출력을 만들 때는 이 틀을 따르기만 하면 되고, 판정 로직은 몰라도 됩니다.
- D의 화면과 출력 프로그램은 **같은 상태 스트림(`/api/events`)**을 각각 받아 표시·재생합니다.

### C → D 출력 (현재 구현)

- **판정은 C의 Python(hub)만 합니다.** 보여 줄 내용(색, 제목, 안내 문구, 요청 행동, 음성)도 C가 판정에서 정해 보냅니다.
- D의 화면(`web/screen/app.js`)과 출력 프로그램은 C가 보낸 표시·음성·신호등 값을 따릅니다.
- 상태 메시지를 1초 넘게 받지 못하면 화면과 D 출력 프로그램이 빨강으로 바꿉니다. 출력 프로그램 갱신에 대한 500 ms 감시는 별개입니다. ESP32 구성에서는 별도 펌웨어 워치독을 씁니다.
- 연결 규격은 [UI_SCREEN.md](UI_SCREEN.md)에 있습니다. 규격과 Python 쪽(C의 상태 서버, D의 출력 프로그램, `ui/`)은 판정 담당이, 화면 JS(`web/screen/`)는 화면 담당이 만듭니다.

### D → C 이용자 입력

| 상태 | 경로 | 처리 |
|---|---|---|
| 구현됨(PR #33) | `POST /api/wizard/<action>` | D가 화면의 `wizard.token`을 보냅니다(`web/screen/app.js` `requestWizard()`). C의 `ui/state_server.py` `do_POST()`·`_wizard()`가 요청을 읽고 `hub/runner.py` `Hub.submit_action()`으로 전달합니다. |
| 구현 전 | 입력 인증과 관리자 초기화 권한 확인 | 현재 위저드 API는 단계·token을 검사합니다. 관리자 인증과 요청의 접근 제어는 후속 항목입니다. |
| 구현됨 | `POST`·`GET /api/evidence/<confirm_id>/<node>/<i>` | 탐지 근거 사진. 카메라 Pi의 `node/evidence.py`가 감지 박스만 잘라 올리고, C의 `hub/evidence.py`가 지금 검사의 사진만 메모리에 둡니다. D는 `wizard.evidence` 주소를 불러와 표시합니다. 보고 UDP와 분리된 경로이며 판정에 쓰지 않습니다([COMM_PROTOCOL.md §9.3](COMM_PROTOCOL.md#93-노드--c--d-탐지-근거-사진-http)). |

요청·응답 규격은 [COMM_PROTOCOL.md §9](COMM_PROTOCOL.md#9-dec-013-검사-회차-통신), SSE 화면 계약은 [UI_SCREEN.md](UI_SCREEN.md)를 봅니다.

### 신호등을 ESP32로 거치는 이유
Pi에 바로 연결하면, 프로그램이 죽었을 때 신호등이 **마지막 색(초록)으로 남을 수 있습니다.** ESP32는 D의 출력 프로그램에게서 **500 ms 동안 소식이 없으면 스스로 운행 불가 표시로 바꿉니다**(워치독). D의 출력 프로그램은 C의 상태가 끊기면 ESP32에 초록을 보내지 않으므로, C가 멈춰도 같은 결과가 됩니다.

**실기 기본 신호등은 Pi D GPIO LED입니다.** 키오스크 실행기가 `config/output_d.yaml`의 주소·출력을 Pi 설정으로 덮어씁니다. 원본은 루프백 주소에 `backend: mock`, `player: log`입니다. 별도 실행할 때는 C 주소, `backend: gpiozero`, `player: command`를 지정합니다. Pi D 전체가 멈추면 마지막 색이 남을 수 있고 전원이 끊기면 LED가 꺼질 수 있습니다(§10 W9). 선택 구성인 ESP32는 `light` 출력과 펌웨어 워치독을 사용합니다.

### 관리자 호출 상태 (DEC-008·DEC-013)

| 상태 | 처리 |
|---|---|
| 구현됨(PR #33) | `hub/wizard.py`의 `WizardFSM.handle()`·`_finish_inspection()`은 SOS 또는 연속 실패 한도에서 `CALL_ADMIN`으로 전환합니다. 감지와 확인 불가를 함께 셉니다. `admin_reset`으로 Q1에 복귀합니다. | 관리자 호출 조건 확정은 TODO입니다.
| 구현 전 | 실제 관리자 알림, 수신 확인·이력 관리, 인증된 복구 절차는 후속 항목입니다. |

---

## 6. 검사 회차 (DEC-013)

| 상태 | 기능 | 코드·동작 |
|---|---|---|
| 구현됨(PR #33) | 검사 시작·재검사 | `hub/runner.py`의 `Hub.__init__()`은 위저드 사용 시 자동 재확인을 끕니다. `WizardFSM._start_inspection()`은 버튼 입력에 따라 새 `confirm_id`를 만들고 `Inspection.step()`은 A·B·RGB의 동일 번호 응답을 검사합니다. |
| 구현됨(PR #33) | 검사 결과·출력 | `WizardFSM.step()`·`handle()`이 검사 결과를 유지하고 Q2 응답, 입력 제한 시간, 허가 유지 시간을 처리합니다. `ui/output_fsm.py`의 `OutputFsm.step()`과 `common/verdict.py`의 `Verdict.safe`는 위저드에서 `PERMIT`일 때만 모의 허가를 냅니다. |
| 범위 밖(팀 결정) | Q2 근거 재검증·재진입 감지 | Q2 수락 시 근거를 다시 확인하지 않습니다. Q2 대기·허가 중 재진입은 판정에 반영하지 않습니다(DEC-013). |

현장 `config/field/hub_c.yaml`은 위저드를 켭니다. `hub/config.py`의 `parse_hub_config()`에서 위저드와 `CycleFSM` 동시 활성화를 막습니다. DEC-012 재현은 `config/hub_c_cycle.yaml`을 사용합니다. 단계와 검증 기준은 [SCENARIOS.md](SCENARIOS.md), 판정 구현은 [FSM_FLOW.md](FSM_FLOW.md)에 있습니다.

---

## 7. 코드 구조와 배포 규칙 (중요)

### 7.1 폴더 = 아키텍처 그림의 상자

레포는 하나이고, `src/psafe/` 아래를 **어느 Pi에서 도는 코드인지**로 나눕니다.

```
src/psafe/
├─ common/    모든 Pi 공통: 메시지 형식, 보드 간 통신(UDP), 시계, 설정, 판정 종류
├─ node/      Pi A·B·RGB: 영상 입력 → 카메라 상태 검사 → YOLO → 내 판단(FSM) → C로 보고
├─ hub/       Pi C: aggregator 판정 · wizard 검사 회차 · cycle 자동 사이클
├─ ui/        출력. Pi C: 출력 상태 서버 / Pi D: 음성 · 신호등(GPIO LED 또는 ESP32)
└─ tools/     bench_yolo, fake_hub, fake_nodes, fake_states, fake_wizard, make_voice, sync_report
firmware/esp32/   신호등 ESP32 펌웨어
config/           로컬 시험 설정, DEC-012 재현용 hub_c_cycle.yaml, 출력 설정, field/ 현장 A·B·RGB·C 설정
web/screen/       Pi D 화면(HTML · JS · CSS). 화면 담당이 작성, 파일은 C의 상태 서버가 제공
                  samples/ = 화면 개발용 예시 JSON (코드로 생성: python -m psafe.ui.samples)
deploy/pi_d/      Pi D 화면 실행기(app_kiosk.py, PyQt5) · 부팅 자동 실행 스크립트
scenarios/        자동 시험 시나리오
tests/            자동 테스트 (common · node · hub · ui · tools)
```

| 폴더 | 들어가는 것 | 도는 곳 |
|---|---|---|
| `common/` | 메시지 형식(Report·Control), UDP 전송, 시계, 설정 읽기, 판정 종류(EMPTY/OCCUPIED/CHECKING/UNKNOWN), 출력 틀(Output·VerdictOutput) | 5대 모두 |
| `node/` | Source, Detector(ONNX, TFLite/Coral), Health, FSM, 검사·자동 재확인 응답, 보고 송신 | Pi A·B·RGB |
| `hub/` | 노드 수신 관리, 신선도 검사, 종합(`aggregator.py`), 위저드(`wizard.py`), 자동 사이클(`cycle.py`), 판정 주기 실행 | Pi C |
| `ui/` | 판정 콘솔, 출력 상태 서버 (Pi C) / 신호등(GPIO LED 또는 ESP32), 음성 (Pi D) | Pi C · D |

### 7.2 지켜야 할 규칙

```
 node ──▶ common ◀── hub
             ▲
             └────── ui      (출력 틀 Output·VerdictOutput은 common/output_api.py)
```

1. **`node`와 `hub`·`ui`는 서로 import하지 않습니다.** 양쪽에 필요한 것은 `common`으로 옮깁니다.
2. **메시지 형식은 `common`에만 둡니다.** 보내는 쪽(node)과 받는 쪽(hub)이 반드시 같은 코드를 써야 하기 때문입니다. 복사본을 만들지 않습니다.
3. **`hub`는 `ui`를 import하지 않습니다.** hub는 `common`의 출력 틀(`VerdictOutput`)과 등록부만 알고, 설정 파일에 적힌 이름으로 출력을 만듭니다. 구현체는 `ui`가 등록합니다. 그래서 화면·음성 같은 출력을 추가하거나 바꿔도 판정 코드는 그대로입니다.
4. **`common`을 바꾸면 5대 모두 영향을 받습니다.** 테스트를 통과한 뒤 5대를 같은 커밋으로 한꺼번에 업데이트합니다.

### 7.3 각 Pi가 받는 것: 코드는 통째로, 설치는 역할별로

5대 모두 **같은 레포를 통째로 받고(`git clone`), 설치할 때 자기 역할에 필요한 것만** 설치합니다. 어떤 역할로 돌지는 실행할 때 주는 설정 파일이 정합니다.

| 보드 | 실제로 쓰는 코드 | 설치 | 실행 |
|---|---|---|---|
| Pi A · B · RGB | `common` + `node` | `pip install -e ".[node]"` | `python -m psafe --config config/field/node_a.yaml` (A 예시. B·RGB는 §1의 해당 설정 사용) |
| Coral을 꽂은 카메라 Pi | `common` + `node` | `pip install -e ".[node,tflite]" -c requirements/tpu-py312.txt` (Python 3.12) | 위와 같음 (설정에서 Coral 검출기 선택) |
| Pi C | `common` + `hub` + `ui` | `pip install -e ".[hub]"` | `python -m psafe --config config/field/hub_c.yaml` |
| Pi D | `common` + `ui` | `pip install -e ".[ui]"` | `python3 deploy/pi_d/app_kiosk.py --server http://<C>:8080` (화면 + 음성·신호등 출력 프로그램을 함께 띄움) |
| 개발 PC · CI | 전부 | `pip install -e ".[dev,node,hub,ui]"` | 테스트 · 시뮬레이션 |

설치 그룹별 라이브러리:

| 그룹 | 라이브러리 | 이유 |
|---|---|---|
| 기본 (모두) | numpy, pyyaml | `common`이 씀 |
| `node` | opencv-python-headless, onnxruntime | 영상 처리와 YOLO 추론 |
| `tflite` | tflite-runtime (Python 3.12, numpy<2) | Coral |
| `hub` | (추가 없음) | 판정은 순수 Python |
| `ui` | pyserial (+ 화면·관리자 알림용 라이브러리, 정해지면 추가) | 신호등 ESP32(선택), 출력. Pi D의 GPIO LED·화면은 apt 패키지(`python3-gpiozero`, `python3-pyqt5.qtwebengine`, `deploy/pi_d/README.md`) |

**Pi C·D에는 OpenCV나 YOLO 런타임이 설치되지 않습니다.** 판정과 출력만 하므로 가볍게 유지됩니다.

**폴더 일부만 받지(sparse checkout) 않는 이유**
- `common`은 어차피 모든 Pi에 필요합니다.
- 5대가 **같은 커밋**인지 `git rev-parse --short HEAD` 한 줄로 확인할 수 있어야 합니다. 일부만 받으면 이 확인이 어려워집니다.
- 받지 않은 폴더의 코드는 import되지 않으므로 실행에 영향이 없습니다. 차이는 설치되는 라이브러리뿐이고, 그건 설치 그룹으로 나눕니다.

### 7.4 배포 순서

1. 개발 PC에서 테스트 통과(CI 초록불) 후 main에 머지
2. 각 Pi에서 `git pull` 후 `git rev-parse --short HEAD`로 5대가 같은 커밋인지 확인
3. 설치 그룹이 바뀌었으면 위 표의 설치 명령을 다시 실행
4. 서비스 재시작. D의 자동 실행은 [Pi D 실행 안내](../deploy/pi_d/README.md)를 봅니다.

### 7.5 구조 재구성 진행 상황

사전 MVP(프로토타입)는 기능별 한 패키지(`core/`, `link/`, `safety/`, `sources/`, `detectors/`, `outputs/`)로 만들어 동작과 안전 규칙을 먼저 검증했습니다. 이를 위 구조에 맞게 **계층별로 재구성**하며, 단계마다 해당 테스트를 함께 정리해 CI로 확인합니다.

| 단계 | 내용 | 상태 |
|---|---|---|
| 1 | `common` + 테스트 | 완료 (공통 계층 8개 모듈: 메시지 형식·UDP 전송·노드 수신 관리·시계·설정·판정 종류, 테스트 34개) |
| 2a | `node` 판단 파이프라인: 영상 입력, YOLO 검출(ONNX·Coral), 카메라 상태 검사, 상태 판단(FSM), 감시 영역, 재확인 응답 | 완료 (테스트 50개) |
| 2b | `node` 실행부: 실행기, 보고 송신, 출력(콘솔·화면 표시), 실행 진입점, 설정 파일, 시나리오 | 완료 (누적 테스트 170개, 시나리오 9개, 실시간 테스트 9개). 출력 인터페이스는 Pi C와 함께 쓰므로 `common/output_api.py` |
| 3 | `hub`: 수신 관리·신선도 검사·종합 규칙·판정 주기 실행 | 완료 (hub 테스트 29개, 누적 199개). 출력 틀 `VerdictOutput`을 `common/output_api.py`에 두어 hub가 ui를 import하지 않음 |
| 4 | `ui`: 출력 규격(`contract`), 출력 FSM, 출력 상태 서버, 판정 콘솔 (C) / 출력 프로그램, 신호등 ESP32 프로토콜·시리얼, 음성 (D) + 테스트 | 완료 (`feature/ui`, ui 테스트 42개, 누적 241개 + 실시간 9개). ESP32 펌웨어 `firmware/esp32/` 포함 |
| 5 | 모의 입력·통합 시험, 추론 벤치마크와 출력 도구 | `fake_*`, `bench_yolo`, `make_voice`, `sync_report` 구현. 폴더는 §7.1 참조 |
| 6~ | 실기 입력·출력과 검사 흐름 | picamera2, SSE v1, Pi D 실행기, DEC-012 사이클과 DEC-013 위저드(§5~6) |

---

## 8. 작업 방식

- 변경은 **브랜치 → PR → 머지** 순서로 합니다. 한 PR에는 한 가지 일만 담습니다.
- PR을 올리면 **CI가 자동 테스트와 시뮬레이션 시나리오를 돌립니다** (x86 · ARM64 × Python 3.12 · 3.13). 안전 규칙(예: "사람이 있었는데 비었음이 나간 적 없음")을 깨면 빨간불이 들어옵니다.
- 해야 할 일과 열린 결정은 **Issue**로 관리합니다.

---

## 9. 아직 정하지 않은 것 (Issue로 올릴 항목)

| # | 항목 | 현재 의견 |
|---|---|---|
| 0 | Wi-Fi 구간 대응 | 절전 끔 장시간 재측정. 현장 무응답 기준 2500 ms와 대기용 별도 기준 검토 |
| 1 | RGB 역할과 판정 참여 | 현재 설정은 외부 사람 감지와 필수 검사 참여입니다. 외부 ROI·검출 성능을 확인한 뒤 팀에서 최종 역할을 결정합니다(SCENARIOS E15). |
| 2 | RGB 보고 지연·단절 처리 | 위저드 검사 중 RGB의 응답이 제한 내 없으면 다른 노드의 감지가 없는 한 확인 불가입니다. MCU 감시 대상 확대는 검토 중입니다(DEC-011). |
| 3 | 차량 내부 가시성 | 선팅·가림을 확인 불가로 보내는 `visibility_ok` 기준 미확정 (유리창 개방 절차는 2026-12-02 삭제) |
| 4 | 탐지와 재검사 시간 | 현장 설정의 검사 제한과 연속 실패 한도는 잠정값입니다. 실기 소요 시간과 오탐률을 측정합니다. [SCENARIOS.md §5~6](SCENARIOS.md#5-수치) |
| 5 | Q2와 회차 종료 | 이용자 이탈 감지와 실제 설비 인계 시점은 팀 검토 항목입니다. |
| 6 | 대기 중 추론·하트비트 | 구현 전. 현장 노드는 계속 추론하고 보고합니다. 저주기 대기와 활성 전환은 [COMM_PROTOCOL.md §9.4](COMM_PROTOCOL.md#94-제안-항목과-구현-상태)을 봅니다. |
| 7 | 실기 입력 안정화 | 카메라 첫 시작 실패 복구, crop·ROI 조정, 모델 입력 비율 검증(E-30, E-34) |
| 8 | 이용자 입력과 이미지 | 근거 사진 전달은 구현됨([COMM_PROTOCOL.md §9.3](COMM_PROTOCOL.md#93-노드--c--d-탐지-근거-사진-http)). 버튼·사진 요청의 인증은 [COMM_PROTOCOL.md §9.4](COMM_PROTOCOL.md#94-제안-항목과-구현-상태)을 봅니다. |
| 9 | Coral(1개)을 어느 카메라 Pi에 꽂을지 | 코드는 준비됨. 실제 장치 인식·모델 변환(Colab) 남음. 그 Pi만 Python 3.12 환경 필요 |
| 10 | 관리자 알림 수단 | 알림 채널, 호출 수신 확인, 장애 시 대응을 결정(DEC-008) |
| 11 | 관리자 호출 후 조작 | 현재 초기화는 인증 없이 동작합니다. 관리자 권한 확인과 복구 이력은 DEC-008·013 후속 항목입니다. |
| 12 | 출력 Pi(D) 네트워크 연결 (유선 / Wi-Fi) | Wi-Fi면 C–D 구간도 EXP-012의 Wi-Fi 지연을 받음. D는 1초 무수신이면 빨간 표시로 바뀌므로 안전 쪽이지만, 너무 잦으면 빈 차도 막힘 |
| 13 | 출력 Pi(D) 고장 감시 | D 전체 정지 시 GPIO 보호와 C·관리자 감시 경로 검토(DEC-011, W3·W9) |

---

## 10. 알려진 약점과 위험

현재 코드와 2026-12-01 실기 기록입니다. E-29~34의 조건과 결과는 [EXPERIMENTS.md](EXPERIMENTS.md)를 봅니다.

| # | 약점 | 왜 문제인가 | 지금의 안전장치 | 대응 방향 (제안) | 상태 |
|---|---|---|---|---|---|
| W1 | C–D 단절 시 마지막 출력이 잠시 남음 | D가 무수신을 판단하고 다음 출력 주기에 반영하기까지 시차가 있음 | D 무수신 감시 1초. 출력 프로그램 갱신 감시는 별도 | 실제 빨강 전환 시간 측정, D 연결 방식 검토 | 물리 전환 시간 (미확인) |
| W2 | 검사 중 사람 감지부터 차단 출력까지 지연 | 캡처·추론·UDP·판정·SSE·D 출력 경로를 거침 | 검사 중 `occupied` 응답에서 차단. Q2 대기·허가 중 재진입은 범위 밖(§6) | 검사 중 감지 → 신호등 차단 시간 측정 | (미확인) |
| W3 | D 고장을 C·관리자가 모름 | D 전체 정지와 출력 프로그램 장애의 영향이 다름 | D의 로컬 감시 범위는 §5·W9 참조 | DEC-011과 함께 D 생존 감시 검토 | 미정 (§9-13) |
| W4 | C가 단일 장애점 | C 정지 시 판정·상태 송신 중단 | D가 상태 무수신을 감지해 빨강 표시 | C 기동 절차에서 시험 서비스와 실기 허브 구분(E-31) | 단절·재연결 관찰(EXP-016) |
| W5 | 상태 서버·UDP 보고에 인증이 없음 | 내부망에서 상태 읽기·버튼 입력 가능. UDP 위조 가능성(E-26) | 버튼은 단계·token 확인을 적용하며 `sos`·`admin_reset`은 token을 생략할 수 있음 | POST 접근 제어와 UDP 검증 검토 | 미정 |
| W6 | 음성이 화면보다 늦을 수 있음 | 음성이 지정된 상태로 풀리거나 같은 수준으로 바뀌면 `voice_gap_s` 간격 적용(현장 3초) | 음성이 지정된 더 엄격한 상태로 바뀌면 즉시 재생 요청 | 실기 이용자 안내 확인 | 실제 재생 시각 (미확인) |
| W7 | **선택 구성인 ESP32는 Y/N 두 출력만 사용** | 노랑(Q1·검사 중, 자동 모드는 확인 중·사람 있음)과 빨강은 N이다. 초록도 `PASS_Q2`처럼 허가가 없으면 `CLEAR+N`이다 | Y는 초록·허가가 모두 참일 때만 출력한다 | STATE에 따른 3색 출력은 후속 검토. 기본 GPIO LED는 3색 표시 | ESP32 3색 표시 미구현 |
| W8 | 실기 출력의 검증 범위 | EXP-015에서 C→D SSE, GPIO 갱신·화면 DOM 변경, 음성 재생 시작을 로그로 확인. EXP-016의 DEC-012 `CONFIRMED` 도달 기록은 0회 | D의 수신·출력 로그 | 실제 점등·표시·재생 시각과 종단 지연 측정 | 로그 연동 확인, 물리 지연 (미확인) |
| W9 | GPIO 직접 구동에 독립 워치독이 없음 | Pi D 전체가 멈추면 마지막 색이 남을 수 있고 전원이 차단되면 LED가 꺼질 수 있음 | 출력 프로그램 내부 감시, 실행기의 빨강 유지(§5) | 설비 연동 시 독립 워치독 구성 검토 | 팀 결정 필요 |
| E-29 | 가짜 화면의 처리 부하 | 고해상도 가짜 화면과 실제 카메라의 근거 나이 p99가 819 ms와 410 ms. 입력·스레드 조건도 다름 | 저부하 가짜 화면으로 재시험 | 통신 시험과 실제 입력 시험의 조건을 구분 | 조치함 |
| E-30 | 카메라 첫 시작 실패 | `fps capture 0`, `FAULT(no_frame)`. A에서는 종료 뒤 UDP 포트 점유도 관찰 | C가 확인 불가로 차단. 수동 노드 재시작으로 복구 | 커널 로그·포트 확인 후 재시작. 자동 복구 정책 검토 | 미조치 |
| E-31 | C 시험 서비스 포트 충돌 | `exitguard-c.service`와 실기 허브가 UDP 5005·TCP 8080 사용 | 실기 전에 시험 서비스 중지 | 재부팅 후 비활성 상태 확인 | 재부팅 후 상태 (미확인) |
| E-32 | Wi-Fi 지연이 여러 노드에 동시에 발생 | DEC-012 실기에서 유실 0에도 수신 간격 최대 887 ms, 세 노드에 `stale`·`timeout` | 위저드 검사 중 유효 응답이 부족하면 확인 불가 | 절전 끔 장시간 재측정 | 혼잡·절전의 개별 영향 (미확인) |
| E-33 | DEC-012 RGB 퇴장 집계 누락 | 문 영역과 검출 박스 하단 중앙점이 어긋날 가능성. 오전 6회 중 순퇴장 집계 1회 | 교차검증 미충족 시 사이클 완료 차단 | 현장 위저드는 RGB를 사람 감지에 사용(§1) | 각 요인의 기여도 (미확인) |
| E-34 | 모델 입력 여백 | 4:3 영상의 256×640 letterbox 입력 중 약 47%가 여백 | EXP-014에서 입력 조건 기록 | 입력 비율 변경 시 속도·검출률 비교 | 팀 결정 필요 |
