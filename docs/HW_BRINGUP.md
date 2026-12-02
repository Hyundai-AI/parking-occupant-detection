# 실기 연결 체크리스트 (HW Bring-up)

Pi 5대(A·B·RGB 카메라, C 판정, D 출력)를 실제 장비에 연결할 때 쓰는 문서다. 현장 실행은 `config/field/`의 터치 위저드 설정을 사용한다.

> 갱신 2026-12-01. 실기 이력은 [EXPERIMENTS.md](EXPERIMENTS.md) EXP-013~016 및 [COMM_PROTOCOL.md](COMM_PROTOCOL.md) §6.2.

순서대로 따라가며 `[ ]`를 채우고, 측정값은 §4 표에 바로 적는다.

- EXP-015에서 A·B→C→D 연결을 로그로 확인했다. EXP-016의 DEC-012 검사 사이클 `CONFIRMED` 도달 기록은 없다.
- 실기 연결의 목표는 "전부 완성"이 아니라 **각 구간이 따로 동작하는지 확인하고, 안 되는 곳을 정확히 찾는 것**이다.
- 한 번에 5대를 다 켜지 않는다. **한 구간씩 붙여 가며** 확인한다 (§3 단계 순서).

---

## 0. 성공 기준

| 수준 | 내용 |
|---|---|
| 최소 | C + D 경로 완성: (가짜 노드로) 판정 → 화면·신호등·음성이 실제 장비에서 바뀐다. 카메라 Pi 1대에서 실제 영상 → 모델 → C 보고 |
| 목표 | A·B·RGB 실제 카메라와 C·D를 모두 연결하고 Q1 검사부터 Q2 모의 허가, 경고·재검사, 고장 시연까지 확인 |
| 추가 | 30분 무인 운용, 사각지대 격자 시험, 임계값 1차 조정 |

**위저드 미탐 기준:** 검사 대상에 사람이 있는데 `PASS_Q2`에 도달한 회차는 0회여야 한다(SCENARIOS F4). 한 번이라도 나오면 시험을 멈추고 §5에 기록한다. 신호등 색과 `signal.permit`은 각각 기록한다. 통과 후 재진입은 검사 범위 밖이며 별도 관찰로 남긴다.

---

## 1. TODO (실기 전 준비)

### 1-1. 코드·설정

- [ ] **카메라 인식 확인**: 12-01 기록은 A·B NoIR `imx708_wide_noir`, RGB `ov5647`(DEC-004)
- [x] **CSI용 picamera2 Source 구현** (`src/psafe/node/sources/picamera.py`)
  - picamera2는 pip가 아니라 apt(`python3-picamera2`)로만 설치된다 → 카메라 Pi의 venv는 `--system-site-packages`로 만들어야 한다
- [x] **실기용 설정 파일 묶음** `config/field/` (`node_a`, `node_b`, `node_rgb`, `hub_c`): picamera2 + `yolo_onnx`, `bind: 0.0.0.0`
  - [ ] IP 자리표시자(`C_IP`, `A_IP`, `B_IP`, `RGB_IP`)를 §1-5 IP 계획표 값으로 채워 **PC에서 커밋** → Pi는 `git pull`만. 안 채우면 시작할 때 `must be an IP address`로 멈춘다 (호스트 이름도 거부: 보낼 때마다 다시 조회됨)
  - [ ] 외부 화면(Pi D) 앞 자리를 RGB `fsm.roi`에서 제외한다. 버튼을 누르는 이용자가 ROI에 잡히면 감지 경고가 뜰 수 있다. [SCENARIOS.md §4](SCENARIOS.md#4-엣지-케이스) E15
  - [ ] D의 C 주소는 실행 시 `--server`, 자동 실행 시 `PSAFE_SCREEN_URL`로 지정한다. 기본 신호등은 GPIO LED다
  - 설정 파일을 Pi에서 직접 고치면 `git pull`할 때 충돌이 난다 → 실기용 파일을 따로 만들어 저장소에 넣고, Pi에서는 고치지 않는다
- [ ] DEC-012를 재현할 때만 `config/hub_c_cycle.yaml`과 `config/node_rgb.yaml`의 `exit_tracker`를 참고한다. 실제 영상에서 사이클을 재현하려면 차량·사람 검출 모델과 노드 주소를 확인한다.
- [x] **모델 파일** A·B·RGB는 저장소 루트에서 `yoloModels/yolo26n_640_v1_person_256x640.onnx`를 읽는다. PR #26의 `*_e2e.onnx` 두 파일은 저장소에서 뺐다(2026-12-02). 출력 `[1, 300, 6]`이 검출기의 `[1, 4 + 클래스 수, 앵커 수]` 요구와 맞지 않고, `_e2e` 파일명 때문에 `bench_yolo` 모델 검색과 CI 테스트(`test_discover_models_handles_committed_yolo_models`)가 실패했다. 다시 쓰려면 검출기 출력 처리와 파일명 규칙을 먼저 바꾼다.
- [ ] **측정 도구** 팀 저장소의 추론 측정은 `psafe.tools.bench_yolo`를 쓴다. `psafe.tools.bench`, `camcheck`, `mcucheck`, `commbench` 모듈은 없다. 기존 통신·MCU·USB 카메라 절차에는 외부 도구가 필요하다.
  - CSI 카메라 인식·녹화에는 `rpicam-hello`와 `rpicam-vid`를 쓴다.

### 1-2. 출력 장치 (D)

> 화면 파일(`web/screen/`)과 음성 파일 6개(`assets/voice/`)는 저장소에 포함돼 있다. Pi D 키오스크의 기본 신호등은 GPIO LED다. [Pi D 실행](../deploy/pi_d/README.md)

- [ ] **신호등 (기본: GPIO LED)**: keyestudio 신호등을 Pi D GPIO에 배선 (빨강 GPIO17, 노랑 GPIO27, 초록 GPIO22 — [deploy/pi_d/README.md](../deploy/pi_d/README.md)). 빨강·노랑·초록 3색을 모두 확인한다
  - ESP32를 쓸 때만: 펌웨어 핀 `PIN_GREEN`, `PIN_RED`, `PIN_RELAY`가 `-1` (`psafe_gate.ino:29-31`) → GPIO 번호 입력 → 빌드·업로드. 펌웨어는 노랑을 지원하지 않는다 (E-27, 노랑이 빨강처럼 보임)
- [ ] **음성 파일** `assets/voice/`에 있음: `confirmed.wav`, `checking.wav`, `occupied.wav`, `blocked.wav`, `unknown.wav`, `link_lost.wav` (다시 만들기: `python -m psafe.tools.make_voice`)
- [ ] **화면**: `web/screen/` (화면 실행기 `deploy/pi_d/app_kiosk.py`로 띄움)

### 1-3. 각 Pi 준비

- [ ] ExitGuard에서 **역할별로 설치** (ARCHITECTURE §7.3: Pi마다 배포하는 계층이 다르다)
  - 카메라 Pi (A·B·RGB): `common` + `node` → `pip install -e ".[node]"` (+ CSI면 venv `--system-site-packages`)
  - C: `common` + `hub` + `ui`(상태 서버) → `pip install -e ".[hub]"`
  - D: `common` + `ui` → `pip install -e ".[ui]"`
- [ ] 각 Pi에서 그 역할의 테스트 통과 확인
- [ ] 계층은 달라도 **`common`(메시지 형식·CRC·출력 계약)은 5대가 같은 버전**이어야 한다: `git log -1 --oneline`으로 확인

### 1-4. 챙길 장비

- [ ] 공유기(Wi-Fi): A·B·RGB·C 모두 무선으로 연결
- [ ] (예비) 유선 스위치 + 랜선: Wi-Fi 수신 공백이 반복되면 유선으로 바꿔 보기 위함 (§6-2)
- [ ] 전원 어댑터 5개 + 멀티탭, 방열판·팬 (EXP-005: 방열 없이 79 °C)
- [ ] ESP32 + **데이터용** USB 케이블 (충전 전용 케이블이면 포트가 안 보인다), 신호등, 점퍼선
- [ ] 스피커, 터치스크린 + 케이블, 키보드·마우스 1세트, HDMI 모니터 1대 (디버깅용)
- [ ] 삼각대 3, NIR 조명 2, 줄자 (카메라 위치 기록용)
- [ ] 휴대폰 (반응 시간 영상 촬영, §4 M-11)
- [ ] 노트북 (SSH, 로그 수집, 펌웨어 재업로드)

### 1-5. IP 계획표 (12-01 실기 기준)

| Pi | 역할 | 연결 | IP | hostname | UDP 포트 | 확인 |
|---|---|---|---|---|---|---|
| A | NoIR 노드 | Wi-Fi | 192.168.20.22 | | 5006 | [ ] |
| B | NoIR 노드 | Wi-Fi | 192.168.20.10 | | 5007 | [ ] |
| RGB | RGB 노드 | Wi-Fi | 192.168.20.30 | | 5008 | [ ] |
| C | 허브 + 상태 서버 | Wi-Fi | 192.168.20.42 | | 5005 / TCP 8080 | [ ] |
| D | 출력 | 고정 설치 방식 미정 | 192.168.20.23 | | — | [ ] |

출처는 [COMM_PROTOCOL.md](COMM_PROTOCOL.md) §6.2.1이다. 현장 주소는 기동 전에 확인한다.

---

## 2. Pi 기본 점검 (5대 모두)

| 확인 | 명령 | 통과 기준 |
|---|---|---|
| [ ] IP | `hostname -I` | §1-5 표와 같음 |
| [ ] 서로 보임 | 각 Pi → C: `ping -c 20 <C IP>` | 유실 0 |
| [ ] 코드 버전 | `git log -1 --oneline` | 5대 같은 커밋 (`common` 일치) |
| [ ] 설치 | `python -c "import psafe"` (+ 카메라 Pi: `import cv2, onnxruntime`) | 오류 없음 |
| [ ] 온도 (시작값) | `vcgencmd measure_temp; vcgencmd get_throttled` | 기록. 재부팅 직후 `throttled=0x0` |
| [ ] 시각 | `timedatectl` | NTP 동기화 yes (판정에는 안 쓰지만 **5대 로그를 맞춰 보려면 필요**) |
| [ ] Wi-Fi 절전 (Wi-Fi Pi만) | `iw dev wlan0 get power_save` → `sudo iw dev wlan0 set power_save off` | `off`. 재부팅하면 되돌아오므로 다시 확인 |

---

## 3. 단계별 연결 순서

각 단계를 통과해야 다음 단계로 간다. 막히면 §6 문제 해결표를 본다.

### 3-1. 네트워크만 (프로그램 없이)

- [ ] EXP-012과 같은 조건을 재현하려면 별도 `commbench` 도구를 준비한다(UDP 5 Hz, 60초). 팀 저장소의 [`comm_data/comm_bench`](../comm_data/comm_bench/README.md)는 연속 왕복 시험용이다.
- [ ] A·B·RGB → C의 UDP 결과를 §4 M-1~M-3에 기록. C → D SSE는 별도 기록
- [ ] Wi-Fi 절전 **켬/끔 두 번** 측정 (EXP-012 남은 항목 ⑤)

> M-2의 500 ms는 이전 통신 시험의 비교값이다. 현장 위저드의 노드 무응답 기준은 2500 ms, 검사 제한은 `confirm_timeout_s: 8.0`이다. 판정 틱에서 답을 먼저 평가하고, 부족한 채 제한을 넘기면 확인 불가다. EXP-016에서는 유실 없이도 당시 무응답 기준을 넘었다.

### 3-2. C + D 출력 경로 (카메라 없이)

카메라 없이 먼저 시험한다. 키로 출력 상태를 고르는 시험과 실제 위저드의 모의 노드 시험을 각각 실행할 수 있다.

- [ ] 신호등은 `fake_states`와 D 실행기로 3색을 먼저 확인한다. 포트 충돌을 피하려면 위저드 시연 전에 시험 서버를 종료한다. [D 출력 시험](../deploy/pi_d/README.md)
  - ESP32를 쓰면 펌웨어 핀 설정과 Y/N·워치독을 확인한다(§1-2, F-6, M-15). 기존 `mcucheck` 절차에는 별도 도구가 필요하다.
- [ ] D: 스피커 `aplay assets/voice/confirmed.wav` → 소리 남
- [ ] C: 시험용 `exitguard-c.service`가 설치돼 있으면 `sudo systemctl disable --now exitguard-c.service`로 끈다. `sudo ss -ulnp`와 `sudo ss -tlnp`에서 UDP 5005·TCP 8080 점유를 확인한다. 점유가 남으면 해당 PID의 프로세스 또는 서비스를 확인해 종료한 뒤 허브를 시작한다(E-31).
- [ ] C에서 `PYTHONPATH=src python3 -m psafe.tools.fake_wizard --bind 0.0.0.0`을 실행한다. 모의 A·B·RGB와 C는 메모리 전송을 쓴다. 실제 C 판정·위저드·HTTP 서버와 D 출력을 시험한다. [UI_SCREEN.md §6](UI_SCREEN.md#6-실행)
- [ ] C: 상태 서버 확인 — D(또는 노트북)에서 `curl -N http://<C IP>:8080/api/events` → 200 ms 주기의 SSE 상태
- [ ] D에서 Q1 ‘예’를 눌러 C에 입력이 전달되고, 화면·신호등이 검사 결과에 따라 바뀌는지 확인한다. 실기 허브를 시작하기 전에 시험 서버를 종료한다.
- [ ] D에서 `DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://<C IP>:8080` 실행 → `state: ok`, 흐름에 맞는 GPIO 색과 음성을 확인한다. ESP32는 `--light esp32 --light-port /dev/ttyUSB0`으로 선택한다. Chromium과 출력 프로그램을 따로 실행할 때는 먼저 `config/output_d.yaml`의 C 주소, `backend: gpiozero`, `player: command`를 지정한다. [별도 실행](UI_SCREEN.md#6-실행)
- [ ] 음성이 상태가 바뀔 때만 1번 나온다 (반복·겹침 없음)

### 3-3. 카메라 1대 (A부터)

- [ ] 카메라 인식: CSI `rpicam-hello --list-cameras` / USB `v4l2-ctl --list-devices`
- [ ] 미리보기·녹화: CSI는 `rpicam-vid -t 10000 -o test.h264`. USB의 기존 `camcheck` 절차에는 외부 도구가 필요하다.
- [ ] **녹화 파일을 모든 조건마다 남긴다** (빈 차, 앞좌석, 뒷좌석, 누운 자세, 조명 켬/끔). 실기 중에 못 끝낸 조정은 이 영상으로 노트북에서 계속한다
- [ ] 추론 속도(M-4): `python -m psafe.tools.bench_yolo --model-dir <호환 모델 폴더> --dataset <데이터셋 경로> --threads 3`. 기본 데이터셋 `yolo_v2`는 이 작업 트리에 없다. `images/<split>`과 대응 `labels/<split>`을 준비한다(기본 `test`). 모델 목록만 확인하려면 `--list-models`를 쓴다. M-4에는 현장 256×640 모델 결과를 기록한다. 현재 작업 트리의 `yoloModels/`에는 호환 모델 두 개가 있다.
- [ ] 노드 단독 실행 (hub 없이, console 출력) → 사람이 들어가면 OCCUPIED, 나가면 약 3초 뒤 CLEAR
- [ ] 첫 기동에서 노드 로그의 `fps capture`와 C 수신을 확인한다. `fps capture 0`·`FAULT(no_frame)`이면 §6-2의 카메라 첫 시작 실패 절차를 따른다(E-30).
- [ ] 노드 → C 연결 → C 로그의 `rx` 증가와 `evidence_age_ms`(콘솔의 `age`)를 확인한다. `NodeView.transit_ms`는 내부 값이며 기본 콘솔·SSE JSON에는 없다. RTT는 별도 수신 로그·CSV로 측정한다.

### 3-4. 카메라 3대 (B, RGB 추가)

- [ ] B를 같은 순서로 (3-3)
- [ ] RGB도 §3-3의 순서로 확인한다. 현장 설정은 `config/field/node_rgb.yaml`을 사용하고, 화면 앞 제외 ROI를 점검한다.
- [ ] C 로그에서 세 노드가 모두 `alive`

### 3-5. 전체 동작 (A·B·RGB + C + D)

| 상태 | 실기 확인 | 구현 기준 |
|---|---|---|
| 구현됨(PR #33) | `python -m psafe --config config/field/hub_c.yaml`으로 C를 시작한다. D에서 Q1 ‘예’ → 검사 → Q2 ‘예’로 진행한다. `PASS_Q2`는 초록·허가 없음, `PERMIT`만 모의 허가다 | `hub/runner.py`의 `Hub.tick()`, `hub/wizard.py`의 `WizardFSM.handle()`·`step()` |
| 구현됨(PR #33) | 사람이 잡히면 감지 경고, 카메라 고장이나 무응답으로 검사가 끝나면 확인 불가 경고를 확인한다. 경고의 재검사, 취소, 합산 연속 실패 한도에서의 관리자 호출도 시험한다 | `hub/wizard.py`의 `Inspection.step()`·`WizardFSM._finish_inspection()`, `web/screen/app.js`의 `renderWizard()` |
| 구현 전 | 후속 항목은 근거 사진 전송, 실제 관리자 알림이다 | [SCENARIOS.md §4](SCENARIOS.md#4-엣지-케이스) E12~E14 |
| 범위 밖(팀 결정) | Q2 수락 시 근거 재검증과 Q2 대기·허가 중 재진입 감지 | DEC-013 |

단계 시험은 [SCENARIOS.md §2](SCENARIOS.md#2-메인-시나리오-반드시-통과), 위저드 시험 지표는 [§6](SCENARIOS.md#6-현장-시험-지표)을 따른다. 뒷좌석·누운 자세·쪼그린 자세를 바꿔 반복한다.

### 3-6. 고장 시연 (안전 확인)

| # | 고장 | 기대 동작 | 기준 | 결과 |
|---|---|---|---|---|
| [ ] F-1 | 노드 A 프로그램 강제 종료 후 Q1 ‘예’ | A가 답하지 않고 다른 노드에서도 사람이 감지되지 않으면 검사 시간 초과 뒤 확인 불가. 합산 연속 한도에 닿으면 관리자 호출 | SCENARIOS M5 | |
| [ ] F-2 | 검사 중 A의 Wi-Fi 단절 또는 재부팅 | A가 답하기 전과 `empty`를 저장한 뒤를 각각 시험한다. C는 단절·재부팅만으로 저장된 답을 지우지 않는다. 이미 저장한 `empty`가 같은 검사에 쓰일 수 있다. 아직 받지 못한 답이 계속 부족하면 검사 시간 초과로 처리한다 | SCENARIOS E2·E4 | |
| [ ] F-3 | 카메라 렌즈를 가린 뒤 검사 (손, 천) | 가린 상태에서 `PASS_Q2`에 도달하면 E-01로 기록한다. 검사 대상에 사람이 있었다면 미탐으로도 기록한다. `signal.permit`은 별도로 기록한다 | 미탐 기준 F4 (SCENARIOS) | |
| [ ] F-4 | C 허브 강제 종료 | 마지막 유효 수신부터 1초 초과 뒤 화면·출력의 각 갱신 틱에 빨강. 출력 프로그램은 `link_lost`를 한 번 요청한다. 정상 종료의 `SHUTDOWN`은 별도로 기록한다 | M-14 | |
| [ ] F-5 | D 출력 자식 프로세스 강제 종료 | 기본 GPIO 구성은 키오스크가 자식 종료를 확인한 뒤 빨강 유지를 시도한다. ESP32 구성은 전원을 유지한 채 입력 중단 후 N을 확인한다 | M-15(ESP32) | |
| [ ] F-6 | ESP32 USB 뽑기 → 다시 꽂기 | ESP32 전원이 유지되면 500 ms 초과 무수신 후 N. 적색 점등은 `PIN_RED` 설정이 필요하다. USB가 전원도 공급하면 전원이 끊길 수 있다. D는 1초 간격으로 시리얼 재연결을 시도한다 | 로그 `reconnected` | |
| [ ] F-7 | C 재시작 | 재연결 뒤 Q1부터 시작하고 이전 모의 허가는 해제됨 | SCENARIOS E6 | |
| [ ] F-8 | IR 조명 끄고 검사 | 전체 밝기 기준 위반 시 `too_dark` FAULT를 확인한다. 검출 저하나 미탐은 별도 기록한다 | SCENARIOS E10 | |

---

## 4. 측정 항목과 기준

- **근거** 칸의 기준은 기존 실험·설정에서 가져왔다. **(잠정)** 은 근거 없이 이 문서에서 처음 정한 값, **(유도)** 는 설정값·실측값에서 계산했지만 여유 폭을 임의로 잡은 값이다. 둘 다 §8 목록에 있고, 측정 후 팀이 다시 정한다.
- 보드끼리 시계를 비교하지 않는다(E-17). **여러 Pi에 걸친 시간**(사람 등장 → 신호등)은 로그 시각으로 빼지 말고 **휴대폰 영상 하나에 사람과 신호등이 같이 찍히게** 해서 잰다.

| ID | 측정 | 방법 | 기준 | 근거 | A | B | RGB | D |
|---|---|---|---|---|---|---|---|---|
| M-1 | UDP 왕복 시간 p99 | C의 실기 수신 로그·CSV | ≤ 50 ms | EXP-012 C1 | 54.8 ms / 50.0 ms | 52.7 ms / 42.3 ms | — / 48.8 ms | (미확인) |
| M-2 | UDP 수신 간격 최대 | C의 실기 수신 로그·CSV | < 500 ms (이전 비교 기준) | EXP-012 C2 | 305.4 ms / 271.8 ms | 307.5 ms / 244.1 ms | — / 244.3 ms | (미확인) |
| M-3 | UDP 유실률 | 같은 `boot` 내 `seq` 누락 | 기록 (잠정 ≤ 1 %) | E-19 | 0% / 0% | 0% / 0% | — / 0% | (미확인) |
| M-4 | 추론 시간 p50 (현장 256×640, 3스레드) | `psafe.tools.bench_yolo` | 기록. ≤ 150 ms는 이전 비교값 | EXP-005(별도 320 모델의 파이프라인 148 ms), EXP-014(현장 모델) | | | | — |
| M-5 | 모델 fps (실시간 실행 중) | 노드 metrics 로그 | ≥ 6 fps (유도) | EXP-005 (6.6) | | | | — |
| M-6 | `stale_frame` / `decision_stale` FAULT | 노드 로그, 10분 (잠정) | 0회 | E-08, `max_frame_age_ms` 500 | | | | — |
| M-7 | 온도 (30분 연속 후) | `vcgencmd measure_temp` | < 75 °C (잠정), `get_throttled` 새 비트 없음 | E-09 (80 °C에서 제한 시작) | | | | |
| M-8 | 빈 장면 밝기 / 프레임 차이 | 노드 health 로그. `camcheck` 사용 시 외부 도구 필요 | 기록 → `min_brightness`, `freeze_diff_threshold` 재설정 | EXP-004 | | | | — |
| M-9 | 빈 차에서 오탐 (OCCUPIED) | 10분 빈 장면 (잠정) | 0회 (잠정) | 가용성 | | | | — |
| M-10 | 사람 등장 → 차단 출력 | 휴대폰 영상 | ≤ 1.0 s (잠정) | EXP-009 0.25 s + 추론 시간 | | | | |
| M-11 | 사람 퇴장 → 초록 | 휴대폰 영상 | 기록 (참고: ≈ `clear_time_s` 3 s + 확인. 시뮬 4.5 s) | EXP-009 | | | | |
| M-12 | 노드 종료·Wi-Fi 단절 → 빨강 | 휴대폰 영상 / C 로그 | ≤ 0.6 s (C 판정, 유도), ≤ 1.0 s (신호등, 잠정) | EXP-009 0.52 s | | | | |
| M-13 | 복구 후 늦게 도착한 메시지 | C 수신 기록 또는 별도 `commbench` 측정 | 0개 | EXP-012 C3 | | | | |
| M-14 | C 강제 종료 → D 빨강 | 영상과 D 수신·출력 기록 | ≤ 1.2 s (유도, 실측 목표) | 마지막 유효 수신부터 `stale_ms` 1000 초과, 화면·출력 갱신 틱 | — | — | — | |
| M-15 | D 출력 종료 → ESP32 N (별도 전원 유지) | 영상·허가 출력. 적색은 핀 설정 후 확인 | ≤ 0.6 s (유도) | EXP-006, 펌웨어 워치독 500 ms | — | — | — | |
| M-16 | 30분 무인 운용 중 `*_timeout`, `confirm_timeout` 횟수 | C 로그 | 기록 → 임계값 재결정 | E-19, E-23, E-24 | | | | |
| M-17 | 좌석·자세별 검출 | 격자 위치마다 사람을 두고 A·B·RGB 검출 여부 | 표로 기록. 셋 다 못 보는 곳 = E-22 | E-22 | | | | |

**M-1~M-3 (2026-12-01, 위저드 전환 전)**. 각 칸의 순서는 오전 `e2e1`(EXP-015, A·B·C·D) / 오후 14:37 시연(EXP-016, 5대)이다. 소수점 값은 [COMM_PROTOCOL.md](COMM_PROTOCOL.md) §6.2.1을 따른다.

- 오전 5대 시험(EXP-016)은 세 노드 유실 0건이었다. 지연 악화 때 수신 간격은 최대 887 ms였고 `stale`·`timeout`이 관찰됐다. 같은 구간의 노드별 RTT p99는 COMM_PROTOCOL §6.2.1에 있다.
- D는 SSE로 별도 집계했다. EXP-015는 1,044개 수신, 순서 역전·규격 오류·`link_lost` 0회. EXP-016 오전은 3,911개 수신, 순서 역전·규격 오류 0회, C 재기동 때 `link_lost` 5회와 재연결 1~3초. 오후 14:37 시연의 `link_lost`는 0회다.
- M-9~M-12의 판정 방식과 기준은 이전 자동 재확인·사이클 비교용이다. 현장 위저드는 [SCENARIOS.md §6](SCENARIOS.md#6-현장-시험-지표)의 빈 차 오탐·미탐·Q1부터 결과까지의 시간을 별도로 기록한다. 절전 끔 장시간 재측정과 차단 출력의 물리 지연은 (미확인).

**M-17 기록표 (좌석·자세별)**

| 위치 / 자세 | A | B | RGB | C 판정 | 비고 |
|---|---|---|---|---|---|
| 운전석 앉음 | | | | | |
| 조수석 앉음 | | | | | |
| 2열 좌 / 우 | | | | | |
| 3열 | | | | | |
| 뒷좌석 누움 | | | | | |
| 좌석 사이 쪼그림 | | | | | |
| 차 밖 문 옆 | | | | | |

---

## 5. 로그 수집과 기록 규칙

- **모든 프로세스 출력을 파일로 남긴다.** 예: `python -m psafe --config <파일> 2>&1 | tee logs/<pi>_<시각>.log`
- 시험 하나를 시작할 때마다 시각을 적는다 ("14:32:10 F-2 시작"). 나중에 5대 로그를 이 시각으로 맞춰 본다
- 확인할 로그 줄
  - C: 주기 로그의 `status`·`rx`·`rejected`, 상태 변경 로그의 위저드 단계·실패 횟수·token(`ui/console.py`의 `format_wizard()`)
  - D: `state: ok / link_lost / connecting / bad_message`, `rx {...}`
  - D (ESP32): `ESP32 > GATE Y seq=.. (last sent: Y)`: 보낸 판정과 실제 신호등 상태가 같은지
  - 노드: FSM 상태 변화, FAULT 이유 (`stale_frame`, `frozen_frame`, `too_dark` 등)
- 끝나면 `logs/`, 녹화 영상, §4 표를 노트북으로 모은다 → EXPERIMENTS.md에 **다음 번호(EXP-017부터)**으로 기록

**이상 동작 기록 양식** (특히 미탐 기준 위반)

```
시각:
단계 / 시험:
무엇을 했나:
기대:
실제 (화면 / 신호등 / 음성 / C 판정):
그때의 로그 파일과 줄:
영상 파일:
```

---

## 6. 예상 문제와 디버깅

### 6-1. 미리 정해야 하는 설계 질문

| 질문 | 현재 코드의 동작 | 선택지 |
|---|---|---|
| RGB 판정 참여 | 현재 설정은 외부·출입문 쪽 사람 감지이며, A·B와 함께 필수 검사 대상이다(`config/field/node_rgb.yaml`, `config/field/hub_c.yaml`) | 외부 ROI·성능 확인 후 역할 최종 확정은 팀 결정 |
| 노란불 | GPIO LED는 3색. 선택 구성 ESP32 펌웨어는 Y/N을 출력 | ESP32 3색 전환 검토(E-27) |
| D의 네트워크 | 미정 | 유선 권장 (D 화면·신호등이 Wi-Fi 끊김에 1초 만에 빨강이 됨) |

### 6-2. 증상별 문제 해결표

**네트워크·통신**

| 증상 | 원인 후보 | 확인 방법 | 조치 |
|---|---|---|---|
| C에서 모든 노드가 `*_timeout` | 노드의 `link.hub`가 127.0.0.1, C의 `bind`가 127.0.0.1, IP 틀림 | C에서 `ss -ulnp \| grep 5005` (0.0.0.0인지), `sudo tcpdump -ni any udp port 5005` (패킷이 오는지) | 설정 IP·bind 수정 |
| 한 노드만 `*_timeout` | 그 노드의 설정·네트워크 | 그 노드에서 `ping <C IP>`, tcpdump | 그 노드 설정 수정 |
| `*_no_rtt`가 계속됨 | C → 노드 방향이 안 감 (노드 `bind`가 127.0.0.1, `hub.nodes[].address`가 틀림) | 노드에서 `ss -ulnp`, `tcpdump udp port <노드 포트>` | 노드 bind `0.0.0.0`, C의 노드 주소 수정 |
| `rejected` 숫자가 늘어남 | Pi마다 코드 버전이 다름 (프로토콜·CRC 불일치), 노드 이름이 설정과 다름 | 5대 `git log -1`, C 로그의 rejected 이유 | 같은 커밋으로 맞춤, `link.node` 이름 확인 |
| 자동 재확인에서 UNKNOWN ↔ 정상이 반복됨 | Wi-Fi 공백이 해당 설정의 `node_timeout_ms`를 넘음 | §3-1 M-2, C 로그 | 절전 끔·유선의 효과부터 확인. 현장 위저드의 결과 고정은 SCENARIOS I6 참조 |
| 검사 중 `confirm_timeout` | 답이 부족한 판정 틱에서 검사 제한 초과 | C 로그의 단계와 노드별 무응답, §4 M-2·M-3 | 네트워크를 먼저 확인하고 현장 `confirm_timeout_s`는 실측 후 재검토 |
| 시작 시 `Address already in use` | C 시험용 `exitguard-c.service` 또는 이전 허브·노드가 남음(E-30·31) | `sudo ss -ulnp`, `sudo ss -tlnp`, C에서 `systemctl status exitguard-c.service` | 시험 서비스면 §3-2대로 끈다. 다른 점유는 소유 PID를 확인해 종료한 뒤 재시작 |

**출력 (C 상태 서버 · D)**

| 증상 | 원인 후보 | 확인 방법 | 조치 |
|---|---|---|---|
| D가 계속 `state: connecting` | `state_server.bind`가 127.0.0.1, D의 `server` 주소 틀림 | D에서 `curl -N http://<C IP>:8080/api/events` | bind `0.0.0.0:8080`, 주소 수정 |
| D가 `bad_message` | C와 D의 코드 버전이 다름 (계약 v1 불일치) | 두 Pi `git log -1` | 같은 커밋으로 |
| Chromium 빈 화면 / 404 | 배포 경로·정적 파일 설정 오류 | `curl http://<C IP>:8080/`, `static_dir` 확인 | 팀 저장소에 포함된 `web/screen/`이 C 배포 경로에 있는지 확인 |
| `serial port ... could not be opened` | 포트 이름 다름 (`ttyUSB0` / `ttyACM0`), 권한, 충전 전용 케이블 | `ls -l /dev/serial/by-id/`, `groups` (dialout 있는지), `dmesg \| tail` | 포트 이름 수정 (by-id 경로를 쓰면 바뀌지 않음), `sudo usermod -aG dialout $USER` 후 재로그인, 케이블 교체 |
| ESP32에서 `EMPTY`인데 초록이 꺼짐 | `PASS_Q2` 등 허가 없음 또는 펌웨어 핀 미설정(`-1`) | SSE `signal.permit`과 로그 `GATE Y/N` 확인 | `CLEAR+N`은 초록 허가 출력이 꺼지는 상태다. `GATE Y`인데 꺼져 있으면 핀·배선 확인 후 재업로드 |
| 포트 열 때 1초쯤 빨강 | ESP32가 DTR/RTS로 리셋됨 | 로그 `ESP32 > BOOT` | 정상 동작 (안전 쪽) |
| 소리가 안 남 | 파일 없음, 출력 장치가 HDMI로 잡힘, 볼륨 0 | D 로그 `voice file missing`, `aplay -l`, `alsamixer` | 파일 이름 확인, 출력 장치 선택, `command` 옵션에 `-D <장치>` 추가 |
| 음성이 겹치거나 계속 반복 | `voice_gap_s`, `voice_repeat_s` 설정 | C 로그의 voice seq | 설정 조정 |

**카메라 · 모델 (카메라 Pi)**

| 증상 | 원인 후보 | 확인 방법 | 조치 |
|---|---|---|---|
| `cannot open webcam 0` (CSI 카메라) | `webcam` 설정으로 실행 | `source.name` 확인 | CSI 실기 설정의 `picamera2` 사용 |
| `fps capture 0`, `FAULT(no_frame)` | 카메라 첫 시작 실패(E-30) | `sudo journalctl -k -b`에서 `unicam ... Failed to start media pipeline: -22` 확인 | 노드 재시작. 이전 프로세스가 남으면 UDP 점유 확인. `fps capture`와 C 수신 복구를 확인 |
| `rpicam-hello`에서 카메라가 안 보임 | 리본 케이블 방향·체결, `/boot/firmware/config.txt`의 `camera_auto_detect=1` | `rpicam-hello --list-cameras`, `dmesg \| grep -i imx` | 케이블 재체결 (전원 끄고), 설정 확인 후 재부팅 |
| `import picamera2` 실패 (venv 안) | venv가 시스템 패키지를 못 봄 | `python -c "import picamera2"` | venv를 `--system-site-packages`로 다시 만듦 |
| `model weights not found: yoloModels/...` | ExitGuard 폴더 밖에서 실행했거나 `git pull` 전 | `pwd`, `ls yoloModels/` | ExitGuard 폴더에서 실행, `git pull` |
| `stale_frame` / `decision_stale` FAULT 반복 | CPU 부족: fps 너무 높음, 스레드 4, 과열 | 노드 metrics (모델 fps), `vcgencmd measure_temp` | 카메라 15 fps, 스레드 3, 팬 (EXP-005 기본 구성) |
| 가만히 있는 장면에서 `frozen_frame` | 임계값이 이 카메라에 안 맞음 (E-02) | 빈 장면 health 로그의 diff 값 | `freeze_diff_threshold`를 측정값 아래로, `freeze_frames: 15` |
| `too_dark` | IR 조명 꺼짐·방향, `min_brightness` | health 로그 bright 값 | 조명 확인, 측정값으로 재설정 |
| 사람이 있는데 검출 안 됨 (NoIR 흑백) | 모델이 IR 영상에 약함, conf 너무 높음, ROI 밖 | 녹화 영상을 노트북 viewer로 재생 | `conf_threshold`·`person_conf_low` 조정은 기록만 하고, 파인튜닝 데이터로 영상 보관 |
| 렌즈를 가렸는데 `PASS_Q2` | E-01 (미해결 1순위) | 화면 단계와 `signal.permit` 확인 | E-01로 기록. 검사 대상에 사람이 있었다면 미탐으로 기록 |

**Pi 공통**

| 증상 | 원인 후보 | 확인 방법 | 조치 |
|---|---|---|---|
| 점점 느려짐 | 과열 스로틀링 | `vcgencmd get_throttled` (0x0이 아니면 제한 발생) | 방열판·팬, 케이스 열기 |
| 갑자기 재부팅·USB 장치가 끊김 | 전원 부족 (특히 ESP32·카메라를 같이 단 Pi) | `vcgencmd get_throttled`의 저전압 비트, `dmesg` | 정격 어댑터 (5V 3A) |
| 로그 시각이 Pi마다 다름 | NTP 미동기 | `timedatectl` | 판정과 무관. 로그 비교할 때만 영향 → 시험 시작 시각을 따로 적는다 |

---

## 7. 실기 후 할 일

- [ ] EXP-013~016에 이어 다음 실기 로그·영상·§4 표를 수집한다
- [ ] 측정값으로 다시 정할 임계값 목록을 팀에 올림: `node_timeout_ms`, `max_evidence_age_ms`, `confirm_timeout_s`, `confirm_frames`, `clear_time_s`, `clear_min_frames`, health 값, `stale_ms`(D)
- [ ] 이상 동작 기록(§5)을 이슈로 등록 (버그 템플릿)
- [ ] .22의 `/etc/sudoers.d/commbench-nft` 삭제 (통신 실험이 끝났으면)
- [ ] 카메라 첫 시작 실패, C 시험 서비스 충돌, Wi-Fi 장시간 시험, 렌즈·차량 내부 가시성 검증을 추적한다
- [ ] §8의 임의로 정한 값을 측정 결과와 비교해 팀에서 확정하거나 폐기

---

## 8. 이 문서에서 임의로 정한 것 (팀 확인 필요)

기존 실험(EXPERIMENTS)·결정(DECISIONS)·코드 설정값에 근거가 **없거나**, 근거는 있지만 **여유 폭을 임의로 잡은** 것들이다.
측정 전까지는 "이 값으로 일단 판단해 본다"는 뜻이고, 확정값이 아니다. 코드 설정값(`node_timeout_ms` 등)은 하나도 바꾸지 않았다.

### 8-1. 측정 기준값

| # | 항목 | 정한 값 | 종류 | 왜 이 값인가 | 확정 방법 |
|---|---|---|---|---|---|
| 1 | M-3 유실률 | ≤ 1 % | 잠정 | 근거 없음. 보고 200 ms 간격에서 1 %면 20초에 1개 정도라 `*_timeout`(연속 유실 필요)으로 이어지기 어렵다고 봄 | M-16의 `*_timeout` 횟수와 같이 보고 결정 (E-19) |
| 2 | M-4 추론 p50 | ≤ 150 ms (이전 비교값) | 유도 | EXP-005의 320 모델 파이프라인 148 ms에서 정한 값. 256×640의 추론 단독 기준은 미확정 | `bench_yolo`로 현장 모델을 측정 |
| 3 | M-5 모델 fps | ≥ 6 fps | 유도 | EXP-005 실측 6.6 fps에서 내림 | 〃 |
| 4 | M-6 측정 시간 | 10분 | 잠정 | 근거 없음. 실기 시간 안에서 할 수 있는 길이 | 30분 무인 운용(M-16)으로 대체 가능 |
| 5 | M-7 온도 | 30분 후 < 75 °C | 잠정 | Pi 4는 80 °C에서 클럭 제한이 시작되므로 5 °C 여유를 둠. 30분은 EXP-011 무인 운용 시간에 맞춤 | 장시간 정상상태 온도 측정 (E-09) |
| 6 | M-9 빈 차 오탐 | 10분 동안 0회 | 잠정 | 근거 없음. 가용성 기준이라 팀이 허용 횟수를 정해야 함 | 팀 결정 |
| 7 | M-10 사람 등장 → 빨강 | ≤ 1.0 s | 잠정 | EXP-009 판정 0.25 s + 추론·전송·ESP32 몫을 대략 더함. 계산 근거 없음 | 실측 분포를 보고 팀 결정 |
| 8 | M-12 C 판정 | ≤ 0.6 s | 유도 | EXP-009 실측 0.52 s에서 올림 | 실측 |
| 9 | M-12 신호등 | ≤ 1.0 s | 잠정 | C 판정 0.6 s + C→D→ESP32 경로 여유. 계산 근거 없음 | 실측 |
| 10 | M-14 C 강제 종료 → D 빨강 | ≤ 1.2 s | 유도 | 마지막 유효 수신 후 1000 ms 초과와 D 갱신 여유를 포함한 실측 목표 | 화면·신호등을 각각 실측. 정상 종료는 별도 기록 |
| 11 | M-15 D 종료 → ESP32 빨강 | ≤ 0.6 s | 유도 | 워치독 500 ms + 100 ms 여유 (EXP-006은 "약 0.5초"만 기록) | 실측 |

### 8-2. 설정·구성

| # | 항목 | 정한 것 | 이유 | 확인할 사람 |
|---|---|---|---|---|
| 12 | RGB 노드 UDP 포트 | 5008 | `config/field/node_rgb.yaml` 및 실기 허브 설정 | 실기 기동 전 확인 |
| 13 | C·D 연결 방식 | 유선 권장 | EXP-012 Wi-Fi C1 불통과, D는 C 메시지가 1초 끊기면 빨강 | 팀 (장비·배치 제약) |
| 14 | 1차 실기 신호등 | 기본 GPIO LED는 3색 확인. ESP32 선택 시 Y/N 확인 | ESP32 펌웨어의 2상태 출력(E-27) | 팀 |
| 15 | 음성 파일 | 저장소의 WAV 6개로 재생 확인 | §1-2, UI_SCREEN §6 | 화면·음성 담당 |

### 8-3. 진행 방식

| # | 항목 | 정한 것 | 이유 |
|---|---|---|---|
| 16 | 성공 기준 3단계 | 최소 / 목표 / 추가 (§0) | 한 번의 실기에서 다 못 할 경우 우선순위를 미리 정하기 위함 |
| 17 | 연결 순서 | 네트워크 → C+D → 카메라 1대 → 3대 → 전체 → 고장 시연 (§3) | 문제가 생겼을 때 어느 구간인지 바로 알기 위함 |
| 18 | 고장 시연 항목 | F-1~F-8 (§3-6) | 현행 무선 연결과 출력 장치에 맞춰 시연 |
| 19 | 좌석·자세 목록 | M-17 표의 7개 위치 | 카니발 배치안 기준으로 임의로 고름. E-22 격자 시험의 첫 판 |
| 20 | 12-01 실기 기록 | EXP-013~016 | [EXPERIMENTS.md](EXPERIMENTS.md) |
| 21 | 로그 파일 이름 | `logs/<pi>_<시각>.log` | 5대 로그를 나중에 맞춰 보기 위함 |
