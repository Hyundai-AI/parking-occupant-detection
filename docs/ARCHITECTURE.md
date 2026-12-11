# ExitGuard 시스템 구조 (ARCHITECTURE)

- 작성: 2026-11-26 · 갱신: 2026-12-08
- 대상: 팀원 전체. 코드를 몰라도 읽을 수 있게 썼습니다.
- 관련: [`DECISIONS.md`](../DECISIONS.md) DEC-005(보드 구성), DEC-007(상태 표시·운행 제어), DEC-013(검사 회차), DEC-014(UI 흐름·조명)

> **한 줄 요약**
> 카메라 Pi는 검출 결과를 보고하고, C는 위저드 검사와 판정을 맡으며, D는 화면·음성·신호등을 출력하고 이용자 입력을 전달하며, E는 C의 명령으로 적외선 조명을 켜고 끕니다. [SCENARIOS.md](SCENARIOS.md)

---

## 1. 전체 구성: Pi 5대

```
 [Pi A·B] NoIR 차량 내부 ◀── UDP ──▶ [Pi C] 판정 ── HTTP SSE ──▶ [Pi D] 화면·음성·신호등
                                     [Pi C]      ◀─ HTTP POST ── [Pi D] 위저드 버튼
                                     [Pi C]      ── HTTP ──────▶ [Pi E] 적외선 조명 릴레이
```

| 보드 | 카메라 | 하는 일 | 연결 | 설정 파일 |
|---|---|---|---|---|
| Pi A | NoIR | 차량 내부 인원 감지 → C에 보고 | Wi-Fi | `config/field/node_a.yaml` |
| Pi B | NoIR | 차량 내부 인원 감지 → C에 보고 | Wi-Fi | `config/field/node_b.yaml` |
| Pi C | 없음 | 위저드 단계 관리, 검사 결과 종합, SSE 상태 제공 | Wi-Fi | `config/field/hub_c.yaml` |
| Pi D | 없음 | C 상태를 화면·음성·신호등으로 출력하고 이용자 입력 전달 | Wi-Fi | `deploy/pi_d/app_kiosk.py` |
| Pi E | 없음 | C의 켬·끔 요청으로 적외선 조명 릴레이(GPIO26) 제어. 분석 중에만 켬 | Wi-Fi | `src/psafe/light/` (`deploy/run.sh e`, [조명 Pi 안내](../deploy/pi_light/README.md)) |

- **RGB Pi는 쓰지 않습니다.** 12/05 현장 시험 뒤 팀 결정으로 뺐고(2026-12-07), 그 보드(rpi-lhs5979)를 조명 Pi E로 다시 씁니다. 판정은 A·B의 실시간 YOLO만으로 하고, 하차 인원을 셀 필요가 없어졌기 때문입니다. RGB용 코드(`node/exit_tracker.py`, `hub/exit_count.py`, DEC-012 `hub/cycle.py`)는 남아 있지만 현장 설정에서 쓰지 않습니다.

- **5대 모두 같은 코드를 씁니다.** 각 보드가 무슨 일을 할지는 실행할 때 주는 **설정 파일**로 정하고, 설치는 역할에 필요한 것만 합니다(§6.3). 현장 실행 전에 `config/field/`의 IP 자리표시자를 채웁니다. 루트 `config/`의 A·B·C 설정은 로컬 시험용입니다.
  ```
  python -m psafe --config config/field/node_a.yaml    # Pi A (Pi B는 node_b.yaml)
  python -m psafe --config config/field/hub_c.yaml     # Pi C
  python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080  # Pi D
  ```
  현장에서는 위를 한 번에 하는 `deploy/run.sh <a|b|c|d|e>`를 쓴다(코드 받기 → 카메라 설정의 C 주소 채우기 → 가상환경 찾기 → 실행). 보드마다 한 번 `deploy/run.sh <역할> --install`로 별칭을 등록하면 이후에는 `psafe`만 친다. C 주소는 `PSAFE_C_IP`(기본 192.168.20.42). 가상환경은 모든 보드가 `~/psafe-venv`(`deploy/setup_venv.sh <역할>`로 만듦, 다른 곳이면 `PSAFE_VENV`).
- 카메라 Pi ↔ C는 UDP로 보고와 제어 메시지(JSON, **프로토콜 v4, 최대 640 B**)를 주고받습니다. 이전 버전 메시지는 `bad_version`으로 거부되므로 UDP를 쓰는 A·B·C는 같은 커밋으로 업데이트합니다(§6.4). 주소·포트는 [COMM_PROTOCOL.md §2](COMM_PROTOCOL.md#2-현장-구성-2026-12-08)에 있습니다.
- C → D는 HTTP(SSE)로 "보여 줄 상태"를 보냅니다(§5, [UI_SCREEN.md](UI_SCREEN.md)).
- C → E는 HTTP(`POST /light`)로 조명 켬·끔을 보내고, 켜졌다는 응답을 받은 뒤 분석을 시작합니다. 10초 안에 응답이 없으면 분석하지 않고 대기 화면에 점검 배너를 띄웁니다([COMM_PROTOCOL.md §9.6](COMM_PROTOCOL.md#96-c--조명-pie-적외선-조명-http-2026-12-07)). 저장소의 `config/field/hub_c.yaml`은 `hub.light.url: null`이라 현장에서 E 주소를 넣어야 합니다.
- 5대 모두 같은 Wi-Fi에 연결합니다. D → C의 위저드 요청은 HTTP POST를 씁니다(§5).
- 카메라 Pi와 C가 모두 무선이므로 **모든 보고가 Wi-Fi 구간을 지나고, 차 안 카메라(A·B) 보고도 예외가 아닙니다.** 보고 하나가 공유기를 거쳐 무선 구간을 두 번 지나므로 지연과 끊김이 더 커질 수 있습니다. [실험(EXP-012)](EXPERIMENTS.md)에서 Wi-Fi는 지연 기준을 통과하지 못했습니다(수신 공백 최대 약 400 ms, 무응답 기준 500 ms). 자동 모드(`config/hub_c.yaml`)에서는 보고가 늦으면 안전한 쪽(확인 불가 `UNKNOWN`)으로 가지만, 너무 자주 그러면 빈 차도 막힙니다. Wi-Fi 운용 제안은 [COMM_PROTOCOL.md §3](COMM_PROTOCOL.md#3-wi-fi-운용-규칙-제안)에 있습니다. 현장 위저드에서 확인 불가는 경고(`WARNING`)로 갑니다(§2). 그래서 Wi-Fi 끊김이 잦으면 빈 차도 경고가 자주 납니다. C 자체와의 연결이 끊기면 D가 1초 뒤 빨강으로 바꾸는 것은 이와 별개입니다.

---

## 2. 지켜야 할 원칙 3가지

1. **막는 건 빠르게, 푸는 건 느리게.**
   검사 중 한 카메라라도 사람을 확인하면 차단합니다. 통과에는 모든 카메라의 유효한 빈 차량 응답이 필요합니다.
2. **모르면 막는다.**
   이 검사에서 유효한 빈 차량 응답을 아직 받은 적 없는 노드는 통과를 막습니다. C가 저장한 `empty`는 그 노드가 계속 살아 있고(같은 `boot`) 지금도 `empty`라고 보고할 때만 통과 근거가 됩니다. 무응답·재부팅·`pending` 복귀가 보이면 버리고 새 답을 기다립니다. 창문 국소 선팅·가림의 가시성 판별은 구현 전입니다(DEC-004).

   > ⚠️ **안전 원칙은 "확인 불가 = 차단"입니다.** 카메라 고장·무응답·시간 초과는 미검출로 보지 않고, 사람 감지와 같은 경고(`WARNING`)·재검사 흐름을 탑니다. 카메라 한 대만 확인하지 못해도 마찬가지입니다. 발표 시연 버전([`v1.0-demo`](https://github.com/Hyundai-AI/parking-occupant-detection/tree/v1.0-demo))은 현장 실측 테스트(2026-12-05)에서 Wi-Fi 때문에 확인 불가가 잦아 이를 SAFE로 처리했고, 발표 뒤(2026-12-11) 되돌렸습니다. ([FSM_FLOW.md](FSM_FLOW.md#확인-불가--warning-2026-12-11-시연용-예외-되돌림))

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
| Detector | YOLO로 사람을 찾음 (ONNX). 현장 A·B는 `window_band`: 검사 회차 시작 때 창문 모델(side_v2)로 창문을 찾아, 찾으면 그 높이의 1280×384 띠를, 못 찾으면 예전 고정 띠(원본 y 344~728)를 사람 모델(팀 파인튜닝 YOLO26n INT8, 입력 640×192, 2026-12-09)에 넣어 사람을 찾음 | `node/detectors/` |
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

아래는 `config/hub_c.yaml`의 A·B 자동 재확인 설정입니다. 현장 위저드는 같은 UDP 보고 경로에서 1회 검사 흐름([FSM_FLOW.md](FSM_FLOW.md))을 사용합니다. C는 세 가지를 확인합니다.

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
                                                                      └─▶ 신호등 (GPIO LED)
```

- C의 출력 상태 서버는 판정을 받는 출력 하나(`VerdictOutput`)입니다. 틀은 `common/output_api.py`에, 구현체는 `ui/`에 있습니다. 새 출력을 만들 때는 이 틀을 따르기만 하면 되고, 판정 로직은 몰라도 됩니다.
- D의 화면과 출력 프로그램은 **같은 상태 스트림(`/api/events`)**을 각각 받아 표시·재생합니다.

### C → D 출력 (현재 구현)

- **판정은 C의 Python(hub)만 합니다.** 보여 줄 내용(색, 제목, 안내 문구, 요청 행동, 음성)도 C가 판정에서 정해 보냅니다.
- D의 화면(`web/screen/app.js`)과 출력 프로그램은 C가 보낸 표시·음성·신호등 값을 따릅니다.
- 상태 메시지를 1초 넘게 받지 못하면 화면과 D 출력 프로그램이 빨강으로 바꿉니다. 출력 프로그램 갱신에 대한 500 ms 감시는 별개입니다.
- 연결 규격은 [UI_SCREEN.md](UI_SCREEN.md)에 있습니다. 규격과 Python 쪽(C의 상태 서버, D의 출력 프로그램, `ui/`)은 판정 담당이, 화면 JS(`web/screen/`)는 화면 담당이 만듭니다.

### D → C 이용자 입력

| 상태 | 경로 | 처리 |
|---|---|---|
| 구현됨(PR #33) | `POST /api/wizard/<action>` | D가 화면의 `wizard.token`을 보냅니다(`web/screen/app.js` `requestWizard()`). C의 `ui/state_server.py` `do_POST()`·`_wizard()`가 요청을 읽고 `hub/runner.py` `Hub.submit_action()`으로 전달합니다. |
| 구현 전 | 입력 인증과 관리자 초기화 권한 확인 | 현재 위저드 API는 단계·token을 검사합니다. 관리자 인증과 요청의 접근 제어는 후속 항목입니다. |
| 구현됨 | `POST`·`GET /api/evidence/<confirm_id>/<node>/<i>` | 탐지 근거 사진. 카메라 Pi의 `node/evidence.py`가 감지 박스만 잘라 올리고, C의 `hub/evidence.py`가 지금 검사의 사진만 메모리에 둡니다. D는 `wizard.evidence` 주소를 불러와 표시합니다. 보고 UDP와 분리된 경로이며 판정에 쓰지 않습니다([COMM_PROTOCOL.md §9.3](COMM_PROTOCOL.md#93-노드--c--d-탐지-근거-사진-http)). |

요청·응답 규격은 [COMM_PROTOCOL.md §9](COMM_PROTOCOL.md#9-dec-013-검사-회차-통신), SSE 화면 계약은 [UI_SCREEN.md](UI_SCREEN.md)를 봅니다.

### 신호등
**실기 신호등은 Pi D GPIO LED입니다.** 키오스크 실행기가 `config/output_d.yaml`의 주소·출력을 Pi 설정으로 덮어씁니다. 원본은 루프백 주소에 `backend: mock`, `player: log`입니다. 별도 실행할 때는 C 주소, `backend: gpiozero`, `player: command`를 지정합니다. Pi D 전체가 멈추면 마지막 색이 남을 수 있고 전원이 끊기면 LED가 꺼질 수 있습니다.

### 관리자 호출 상태 (DEC-008·DEC-013)

| 상태 | 처리 |
|---|---|
| 구현됨(PR #33) | `hub/wizard.py`의 `WizardFSM.handle()`·`_finish_inspection()`은 화면의 '관리자 호출' 버튼(내부 이름 `sos`) 또는 사람 검출·확인 불가 한도(`max_retries`, 현장 2)에서 `ALERT`(관리자 호출중, 시연용)로 전환하고, 5초와 음성 길이 중 긴 시간(약 5.4초) 뒤 `MANAGER`(호출 완료), 다시 5초 뒤 `STANDBY`로 돌아갑니다. 사람 검출과 확인 불가를 같은 횟수로 셉니다(`v1.0-demo`는 확인 불가를 시연용으로 통과 처리, [FSM_FLOW.md](FSM_FLOW.md#확인-불가--warning-2026-12-11-시연용-예외-되돌림)). 알림·기록은 남기지 않습니다(2026-12-04 결정). `admin_reset`은 어디서든 `STANDBY`로 돌립니다. 관리자 호출은 시연용입니다. |
| 구현 전 | 실제 관리자 알림, 수신 확인·이력 관리, 인증된 복구 절차는 후속 항목입니다. |

---

## 6. 코드 구조와 배포 규칙 (중요)

### 6.1 폴더 = 아키텍처 그림의 상자

레포는 하나이고, `src/psafe/` 아래를 **어느 Pi에서 도는 코드인지**로 나눕니다.

```
src/psafe/
├─ common/    모든 Pi 공통: 메시지 형식, 보드 간 통신(UDP), 시계, 설정, 판정 종류
├─ node/      Pi A·B: 영상 입력 → 카메라 상태 검사 → YOLO → 내 판단(FSM) → C로 보고
├─ hub/       Pi C: aggregator 판정 · wizard 검사 회차
├─ ui/        출력. Pi C: 출력 상태 서버 / Pi D: 음성 · 신호등(GPIO LED)
├─ light/    Pi E: 적외선 조명 릴레이 HTTP 서버 (GPIO26, 포트 8090)
└─ tools/     bench_yolo, bashrc_fix, envcheck, exitcheck, fake_hub, fake_nodes, fake_states, fake_wizard, make_voice, sync_report, voice_check
config/           로컬 시험 설정, DEC-012 재현용 hub_c_cycle.yaml, 출력 설정, field/ 현장 A·B·C 설정
web/screen/       Pi D 화면(HTML · JS · CSS). 화면 담당이 작성, 파일은 C의 상태 서버가 제공
                  samples/ = 화면 개발용 예시 JSON (코드로 생성: python -m psafe.ui.samples)
deploy/pi_d/      Pi D 화면 실행기(app_kiosk.py, PyQt5) · 부팅 자동 실행 스크립트
deploy/pi_light/  Pi E 릴레이 배선 · 자동 실행 서비스(psafe-light.service, 현장 자동 실행은 autostart의 psafe-auto)
deploy/autostart/ 현장 자동 실행 등록(install.sh: A·B·C·E는 systemd psafe-auto, D는 데스크톱 자동 실행)
deploy/setup_venv.sh  역할별 가상환경 만들기(~/psafe-venv)
deploy/run.sh     현장 실행 스크립트 (역할 a|b|c|d|e)
scenarios/        자동 시험 시나리오
tests/            자동 테스트 (common · node · hub · ui · tools)
```

| 폴더 | 들어가는 것 | 도는 곳 |
|---|---|---|
| `common/` | 메시지 형식(Report·Control), UDP 전송, 시계, 설정 읽기, 판정 종류(EMPTY/OCCUPIED/CHECKING/UNKNOWN), 출력 틀(Output·VerdictOutput) | A·B·C·D |
| `node/` | Source, Detector(ONNX), Health, FSM, 검사·자동 재확인 응답, 보고 송신 | Pi A·B |
| `hub/` | 노드 수신 관리, 신선도 검사, 종합(`aggregator.py`), 위저드(`wizard.py`), 판정 주기 실행 | Pi C |
| `ui/` | 판정 콘솔, 출력 상태 서버 (Pi C) / 신호등(GPIO LED), 음성 (Pi D) | Pi C · D |
| `light/` | 조명 릴레이 HTTP 서버. C의 `hub/light.py`가 호출. 30초 동안 새 명령이 없으면 스스로 끔 | Pi E |

**현장에서 쓰지 않는 코드 (보관).** 아래 모듈은 RGB Pi와 녹화 분석을 쓰던 시절의 코드입니다. 2026-12-07 현장 구성(Pi 5대, 실시간 YOLO 판정)에서는 켜지지 않습니다. 발표 뒤 검토(2026-12-11) 결과, 지워서 얻는 것(현장 동작 변화 없음)보다 보드에 주는 위험이 커서 **지우지 않고 보관**합니다. 테스트는 그대로 돌고 있습니다.

지울 때 주의할 점 (나중에 정리한다면):

1. **현장 설정 키를 같은 커밋에서 지운다.** 설정 파서는 모르는 키를 오류로 처리합니다(`common/config.py` `build_dataclass`). 예를 들어 `hub/recap.py`와 설정 `RecapConfig`만 지우고 `config/field/hub_c.yaml`의 `recap:` 키를 남기면 **Pi C가 시작하지 못합니다.** 현장 설정을 읽는 테스트로 확인합니다.
2. **보고 형식은 A·B·C를 동시에 바꾼다.** C는 보고의 `car_present`·`exit_total`·`enter_total`을 반드시 있는 필드로 읽습니다(`common/messages.py` `Report.from_dict`). A·B만 새 코드(필드 없음)로 바꾸면 C가 모든 보고를 거부해 **모든 검사가 확인 불가(빈 차도 경고)**가 됩니다. C를 먼저 바꿔 필드가 없어도 읽게 한 뒤 A·B에서 빼거나, 세 보드를 한 번에 배포합니다. 노트북 테스트로는 확인할 수 없으므로 실기에서 확인합니다.
3. **쓰는 쪽부터 지운다.** 순서는 검사 사이클(C만) → 하차 인원·요약(C와 화면 규격 `wizard.exit_count`·`exit_gap`·`recap`, `web/screen/app.js`) → RGB 출구 추적과 보고 필드(A·B·C)입니다.

| 모듈 | 원래 역할 |
|---|---|
| `node/exit_tracker.py` | RGB 노드의 차량 존재·출입문 퇴장/재진입 추적 |
| `hub/exit_count.py` | RGB 하차 인원 표시 (판정·허가에는 쓰지 않음) |
| `hub/cycle.py` | DEC-012 자동 검사 사이클 (`config/hub_c_cycle.yaml`) |
| `hub/recap.py` | 하차 장면 요약 수신 (현장 설정 `recap: enabled: false`) |

`src/psafe_v2/`는 카메라 Pi A·B 실행 진입점입니다. 녹화를 지운 뒤로는 psafe 노드와 같은 동작이며, 팀 요청으로 진입점 이름은 그대로 둡니다(`deploy/run.sh a|b`).

### 6.2 지켜야 할 규칙

```
 node ──▶ common ◀── hub
             ▲
             └────── ui      (출력 틀 Output·VerdictOutput은 common/output_api.py)
```

1. **`node`와 `hub`·`ui`는 서로 import하지 않습니다.** 양쪽에 필요한 것은 `common`으로 옮깁니다.
2. **메시지 형식은 `common`에만 둡니다.** 보내는 쪽(node)과 받는 쪽(hub)이 반드시 같은 코드를 써야 하기 때문입니다. 복사본을 만들지 않습니다.
3. **`hub`는 `ui`를 import하지 않습니다.** hub는 `common`의 출력 틀(`VerdictOutput`)과 등록부만 알고, 설정 파일에 적힌 이름으로 출력을 만듭니다. 구현체는 `ui`가 등록합니다. 예외 하나: `hub/runner.py`의 `wizard_voice_hold()`는 단계별 음성 길이를 재려고 `ui.output_fsm`의 음성 매핑을 함수 안에서 늦게 읽습니다(C 안에서만). 그래서 화면·음성 같은 출력을 추가하거나 바꿔도 판정 코드는 그대로입니다.
4. **`common`을 바꾸면 모든 Pi가 영향을 받습니다.** 테스트를 통과한 뒤 5대를 같은 커밋으로 한꺼번에 업데이트합니다.

### 6.3 각 Pi가 받는 것: 코드는 통째로, 설치는 역할별로

5대 모두 **같은 레포를 통째로 받고(`git clone`), 설치할 때 자기 역할에 필요한 것만** 설치합니다. 어떤 역할로 돌지는 실행할 때 주는 설정 파일이 정합니다.

| 보드 | 실제로 쓰는 코드 | 설치 | 실행 |
|---|---|---|---|
| Pi A · B | `common` + `node` | `deploy/setup_venv.sh a` (B는 `b`): `~/psafe-venv` + `requirements/node.txt` | `deploy/run.sh a` (`b`) |
| Pi C | `common` + `hub` + `ui` | `deploy/setup_venv.sh c`: `~/psafe-venv`, pip 설치 없음 | `deploy/run.sh c` |
| Pi D | `common` + `ui` | `deploy/setup_venv.sh d`: `~/psafe-venv`, pip 설치 없음 (PyQt5·gpiozero는 apt) | `deploy/run.sh d` (화면 + 음성·신호등 출력 프로그램을 함께 띄움) |
| Pi E | `light` | `deploy/setup_venv.sh e`: `~/psafe-venv`, pip 설치 없음 (gpiozero·lgpio는 apt, [조명 Pi 안내](../deploy/pi_light/README.md)) | `deploy/run.sh e` |
| 개발 PC · CI | 전부 | `pip install -e ".[dev,node,hub,ui]"` (같은 고정 버전) | 테스트 · 시뮬레이션 |

**라이브러리 버전은 고정한다 (2026-12-08).** 예전에는 버전을 적지 않아 설치한 날의 최신판이 깔렸고, 그 결과 5대가 numpy 3종(2.2.4·2.5.5·1.26.4), OpenCV 2종(5.1.0.95·4.11.0.86), 가상환경 이름 5종이었다.
지금은 `requirements/base.txt`(모든 보드)·`requirements/node.txt`(A·B)에 정확한 버전을 적고, `pyproject.toml`도 같은 값이다.
모든 보드가 `/usr/bin/python3`(3.13)로 만든 `~/psafe-venv`(`--system-site-packages`) 하나를 쓴다. `deploy/run.sh`는 실행 전에
`[env] python 3.13.5 | numpy 2.2.4 | ... -> OK` 한 줄을 찍고, 다르면 무엇이 다른지 경고한다(`python -m psafe.tools.envcheck`).
psafe는 pip로 설치하지 않는다(`run.sh`가 `PYTHONPATH=src`). 예전 editable 설치가 다른 저장소·포크를 가리키던 일이 있었다.

| 라이브러리 | 버전 | 설치 | 보드 |
|---|---|---|---|
| Python | 3.13.5 | OS (Debian 13 trixie) | 전부 |
| numpy | 2.2.4 | apt `python3-numpy` (pip로 바꾸지 않음: picamera2·simplejpeg가 이 판으로 빌드됨) | 전부 |
| PyYAML | 6.0.2 | apt `python3-yaml` | 전부 |
| onnxruntime | 1.32.0 | pip | A·B |
| opencv-python-headless | 4.11.0.86 | pip (OpenCV 패키지는 이것 하나만) | A·B |
| flatbuffers · protobuf · packaging | 25.12.19 · 7.36.2 · 25.0 | pip (onnxruntime 의존. packaging은 apt 판이 있으면 그것) | A·B |
| picamera2 · libcamera · simplejpeg | 0.3.39 · 0.8.0 · 1.8.1 | apt | A·B |
| gpiozero · lgpio | 2.0.1 · 0.2.2 | apt | D·E |
| PyQt5 · QtWebEngine | 5.15.11 · 5.15.7 | apt | D |

설치 그룹별 라이브러리 (개발 PC의 `pip install -e ".[그룹]"`):

| 그룹 | 라이브러리 | 이유 |
|---|---|---|
| 기본 (모두) | numpy, pyyaml | `common`이 씀 |
| `node` | opencv-python-headless, onnxruntime | 영상 처리와 YOLO 추론 |
| `hub` | (추가 없음) | 판정은 순수 Python |
| `ui` | (추가 없음. 화면·관리자 알림용 라이브러리는 정해지면 추가) | 출력. Pi D의 GPIO LED·화면은 apt 패키지(`python3-gpiozero`, `python3-pyqt5.qtwebengine`, `deploy/pi_d/README.md`) |

**Pi C·D에는 OpenCV나 YOLO 런타임이 설치되지 않습니다.** 판정과 출력만 하므로 가볍게 유지됩니다.

**폴더 일부만 받지(sparse checkout) 않는 이유**
- `common`은 어차피 모든 Pi에 필요합니다.
- 모든 Pi가 **같은 커밋**인지 `git rev-parse --short HEAD` 한 줄로 확인할 수 있어야 합니다. 일부만 받으면 이 확인이 어려워집니다.
- 받지 않은 폴더의 코드는 import되지 않으므로 실행에 영향이 없습니다. 차이는 설치되는 라이브러리뿐이고, 그건 설치 그룹으로 나눕니다.

### 6.4 배포 순서

1. 개발 PC에서 테스트 통과(CI 초록불) 후 main에 머지
2. 각 Pi에서 `git pull` 후 `git rev-parse --short HEAD`로 5대가 같은 커밋인지 확인
3. 설치 그룹이 바뀌었으면 위 표의 설치 명령을 다시 실행
4. 서비스 재시작. D의 자동 실행은 [Pi D 실행 안내](../deploy/pi_d/README.md), E는 [조명 Pi 안내](../deploy/pi_light/README.md)를 봅니다. 현장 자동 실행([deploy/autostart](../deploy/autostart/README.md))을 등록한 A·B·C·E는 `git pull` 뒤 `sudo systemctl restart psafe-auto`로 재시작합니다(E의 예전 `psafe-light`를 대신함).

---

## 7. 작업 방식

- 변경은 **브랜치 → PR → 머지** 순서로 합니다. 한 PR에는 한 가지 일만 담습니다.
- PR을 올리면 **CI가 자동 테스트와 시뮬레이션 시나리오를 돌립니다** (x86 · ARM64 × Python 3.12 · 3.13). 안전 규칙(예: "사람이 있었는데 비었음이 나간 적 없음")을 깨면 빨간불이 들어옵니다.
- 해야 할 일과 열린 결정은 **Issue**로 관리합니다.
