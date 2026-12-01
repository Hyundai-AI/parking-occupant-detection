# 실기 연결 체크리스트 (HW Bring-up)

Pi 5대(A·B·RGB 카메라, C 판정, D 출력)를 실제 장비에 연결할 때 쓰는 문서다.

> 작성 2026-11-29, 1차 실기 2026-11-30. 문서 안의 "현재 코드" 설명은 작성 시점의 main(`28cc005`) 기준이다. 코드가 바뀌면 §1·§6을 다시 확인한다.

순서대로 따라가며 `[ ]`를 채우고, 측정값은 §4 표에 바로 적는다.

- 작성 시점까지의 확인은 **노트북에서 프로세스 여러 개 + 가짜 ESP32**까지다 (ARCHITECTURE W8).
- 실기 연결의 목표는 "전부 완성"이 아니라 **각 구간이 따로 동작하는지 확인하고, 안 되는 곳을 정확히 찾는 것**이다.
- 한 번에 5대를 다 켜지 않는다. **한 구간씩 붙여 가며** 확인한다 (§3 단계 순서).

---

## 0. 성공 기준

| 수준 | 내용 |
|---|---|
| 최소 | C + D 경로 완성: (가짜 노드로) 판정 → 화면·신호등·음성이 실제 장비에서 바뀐다. 카메라 Pi 1대에서 실제 영상 → 모델 → C 보고 |
| 목표 | A·B·RGB 3대 실제 카메라 + C + D 전부 연결, 사람 등장/퇴장에 신호등이 맞게 반응. 고장 시연(§3-6) 통과 |
| 추가 | 30분 무인 운용, 사각지대 격자 시험, 임계값 1차 조정 |

**절대 기준 (어떤 단계에서도):** 사람이 구역 안에 있는데 **초록불·운행 허가가 나온 적이 0회**. 한 번이라도 나오면 그 자리에서 멈추고 기록한다 (§5 기록 양식).

---

## 1. TODO (실기 전 준비)

### 1-1. 코드·설정

- [ ] **카메라 종류 확인**: NoIR·RGB가 CSI 카메라 모듈인지 USB인지 (모델명까지)
- [ ] CSI라면 **picamera2 Source 구현** (ARCHITECTURE §300 "실기 전에 필요"). 현재 코드의 `webcam`은 cv2라 CSI 카메라를 못 연다 (`webcam.py` 주석)
  - picamera2는 pip가 아니라 apt(`python3-picamera2`)로만 설치된다 → 카메라 Pi의 venv는 `--system-site-packages`로 만들어야 한다
  - 구현이 늦어지면 대안: `rpicam-vid`로 녹화 → `video` Source로 재생 (모델·통신 확인만 가능, 실시간 아님)
- [x] **실기용 설정 파일 묶음** `config/field/` (`node_a`, `node_b`, `node_rgb`, `hub_c`): picamera2 + `yolo_onnx`, `bind: 0.0.0.0`
  - [ ] IP 자리표시자(`C_IP`, `A_IP`, `B_IP`, `RGB_IP`)를 §1-5 IP 계획표 값으로 채워 **PC에서 커밋** → Pi는 `git pull`만. 안 채우면 시작할 때 `must be an IP address`로 멈춘다 (호스트 이름도 거부: 보낼 때마다 다시 조회됨)
  - [x] ~~RGB용 COCO 모델(사람+차) 준비~~ — 터치 위저드로 바꾸면서 RGB도 사람만 본다. 팀 모델 사용 (`config/field/node_rgb.yaml`). 자동 사이클(DEC-012)로 돌아갈 때만 필요
  - [ ] RGB `fsm.roi`에서 외부 화면(Pi D) 앞 자리 빼기 — 안 빼면 버튼을 누르는 이용자가 사람으로 잡혀 매번 빨강 (SCENARIOS E15)
  - [ ] `output_d`: `server: http://<C IP>:8080`, light → `serial` + 포트, voice → `command`
  - 설정 파일을 Pi에서 직접 고치면 `git pull`할 때 충돌이 난다 → 실기용 파일을 따로 만들어 저장소에 넣고, Pi에서는 고치지 않는다
- [ ] **RGB를 판정에 어떻게 넣을지 결정** (§6-1). 현재 Aggregator는 RGB도 A·B와 똑같이 다룬다
- [x] **모델 파일** A·B용 팀 모델은 저장소 `yoloModels/`에 있다 (`git pull`로 받음). 실행은 ExitGuard 폴더에서 (상대 경로)
- [ ] **측정 도구**: `bench`, `camcheck`, `mcucheck`, `commbench`는 팀 저장소에 없다 (step5 sim-tools 전). 개인 저장소 복사본으로 가져가거나 step5를 먼저 넣는다
  - `camcheck`도 cv2 기반이라 CSI 카메라에서는 `rpicam-hello` / `rpicam-vid`로 대신한다

### 1-2. 출력 장치 (D)

> 2026-11-30 갱신: 화면(`web/screen/index.html`, PR #16)과 음성 파일(`assets/voice/`)이 저장소에 들어왔고, 신호등 기본값이 Pi D GPIO LED가 됐다 (`config/output_d.yaml`, [deploy/pi_d/README.md](../deploy/pi_d/README.md)).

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
- [ ] (예비) 유선 스위치 + 랜선: Wi-Fi 수신 공백이 500 ms를 넘을 때 유선으로 바꿔 보기 위함 (§6-2)
- [ ] 전원 어댑터 5개 + 멀티탭, 방열판·팬 (EXP-005: 방열 없이 79 °C)
- [ ] ESP32 + **데이터용** USB 케이블 (충전 전용 케이블이면 포트가 안 보인다), 신호등, 점퍼선
- [ ] 스피커, 터치스크린 + 케이블, 키보드·마우스 1세트, HDMI 모니터 1대 (디버깅용)
- [ ] 삼각대 3, NIR 조명 2, 줄자 (카메라 위치 기록용)
- [ ] 휴대폰 (반응 시간 영상 촬영, §4 M-11)
- [ ] 노트북 (SSH, 로그 수집, 펌웨어 재업로드)

### 1-5. IP 계획표 (실기 장소에서 채움)

| Pi | 역할 | 연결 | IP | hostname | UDP 포트 | 확인 |
|---|---|---|---|---|---|---|
| A | NoIR 노드 | Wi-Fi | | | 5006 | [ ] |
| B | NoIR 노드 | Wi-Fi | | | 5007 | [ ] |
| RGB | RGB 노드 | Wi-Fi | | | 5008 | [ ] |
| C | 허브 + 상태 서버 | Wi-Fi (가능하면 유선) | | | 5005 / TCP 8080 | [ ] |
| D | 출력 | 미정 | | | — | [ ] |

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

- [ ] C ↔ 각 Pi 통신 측정 (EXP-012와 같은 도구, 5 Hz, 60초)
  ```
  C:    python -m psafe.tools.commbench server --proto udp --bind 0.0.0.0:6000 --log srv_<노드>.csv
  노드: python -m psafe.tools.commbench client --proto udp --server <C IP>:6000 --rate 5 --seconds 60 --log cli_<노드>.csv
  분석: python -m psafe.tools.commbench analyze cli_<노드>.csv srv_<노드>.csv
  ```
- [ ] A·B·RGB(모두 Wi-Fi), D 각각 → §4 M-1~M-3에 기록
- [ ] Wi-Fi 절전 **켬/끔 두 번** 측정 (EXP-012 남은 항목 ⑤)

> 여기서 M-2(수신 간격 최대)가 500 ms를 넘으면, 판정 프로그램을 켜도 `*_timeout` → UNKNOWN이 계속 깜빡인다. 프로그램 문제가 아니라 네트워크 문제이므로 **여기서 먼저 해결한다** (유선 전환, 절전 끔, 공유기 채널).

### 3-2. C + D 출력 경로 (카메라 없이)

카메라 대신 dummy 노드를 쓴다. dummy 노드는 노트북이나 C에서 돌려도 된다.

- [ ] D: 신호등 점검 `PYTHONPATH=src python3 -m psafe.tools.fake_states` + `app_kiosk.py` → 키 1~8로 빨강·노랑·초록이 실제로 켜진다 ([deploy/pi_d/README.md](../deploy/pi_d/README.md))
  - ESP32를 쓸 때만: `python -m psafe.tools.mcucheck --port /dev/ttyUSB0` → 7개 항목 통과
- [ ] D: 스피커 `aplay assets/voice/confirmed.wav` → 소리 남
- [ ] C: 허브 실행 → 로그 `hub C ... listening on 0.0.0.0:5005`
- [ ] C: 상태 서버 확인 — D(또는 노트북)에서 `curl -N http://<C IP>:8080/api/events` → 200 ms마다 JSON 한 줄씩
- [ ] dummy 노드 A·B를 C에 연결 → C 로그 `status: EMPTY (confirmed)` 또는 시나리오대로 바뀜
- [ ] D: 화면·음성·신호등 동시 실행 `DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://<C IP>:8080` → 출력 프로그램 로그 `state: ok`, GPIO LED 색과 화면이 판정과 같다 (ESP32 구성은 `--light esp32 --light-port /dev/ttyUSB0` + 로그 `ESP32 > GATE Y/N`, Chromium 키오스크로 따로 띄울 때는 `python -m psafe --config config/output_d.yaml` + `chromium --kiosk ...`)
- [ ] 음성이 상태가 바뀔 때만 1번 나온다 (반복·겹침 없음)

### 3-3. 카메라 1대 (A부터)

- [ ] 카메라 인식: CSI `rpicam-hello --list-cameras` / USB `v4l2-ctl --list-devices`
- [ ] 미리보기·녹화: CSI `rpicam-vid -t 10000 -o test.h264` / USB `camcheck`
- [ ] **녹화 파일을 모든 조건마다 남긴다** (빈 차, 앞좌석, 뒷좌석, 누운 자세, 조명 켬/끔). 실기 중에 못 끝낸 조정은 이 영상으로 노트북에서 계속한다
- [ ] 추론 속도 `python -m psafe.tools.bench_yolo --model-dir yoloModels --threads 3` → M-4
- [ ] 노드 단독 실행 (hub 없이, console 출력) → 사람이 들어가면 OCCUPIED, 나가면 약 3초 뒤 CLEAR
- [ ] 노드 → C 연결 → C 로그의 `rx`가 늘고, A의 `transit_ms`가 나온다 (`*_no_rtt`가 계속되면 §6 참고)

### 3-4. 카메라 3대 (B, RGB 추가)

- [ ] B를 같은 순서로 (3-3)
- [ ] RGB를 같은 순서로 + §6-1 결정대로 hub 설정
- [ ] C 로그에서 세 노드가 모두 `alive`

### 3-5. 전체 동작 (A·B·RGB + C + D)

- [ ] 켜진 뒤 빈 차 → 화면 "대기 중입니다", 초록불 (음성 없음)
- [ ] 사람이 앞좌석에 탐 → 노랑 "차량 안에 사람이 있습니다", 음성 `occupied` → M-10 (ESP32 구성이면 신호등은 빨강처럼 보임)
- [ ] 사람이 내림 → 노랑 "확인 중입니다" → 초록 "확인이 끝났습니다", 음성 `confirmed` → M-11
- [ ] 뒷좌석, 누운 자세, 아이 크기(쪼그림) 각각 반복

### 3-6. 고장 시연 (안전 확인)

| # | 고장 | 기대 동작 | 기준 | 결과 |
|---|---|---|---|---|
| [ ] F-1 | 노드 A 프로그램 강제 종료 (Ctrl+C 말고 `kill -9`) | C: `A_timeout` → UNKNOWN → 빨강 | M-12 | |
| [ ] F-2 | A 랜선 뽑기 → 5초 뒤 다시 꽂기 | 빨강 → 다시 꽂으면 재확인 후 초록. 늦게 도착한 메시지 0 | M-12, M-13 | |
| [ ] F-3 | 카메라 렌즈 가리기 (손, 천) | 빨강 (UNKNOWN 또는 OCCUPIED). **초록이면 E-01 재현 → 기록** | 절대 기준 | |
| [ ] F-4 | C 허브 강제 종료 | D: 1초 안에 빨강 + `link_lost` 음성 1번 | M-14 | |
| [ ] F-5 | D 출력 프로그램 강제 종료 | ESP32 워치독이 약 0.5초 뒤 빨강 | M-15 | |
| [ ] F-6 | ESP32 USB 뽑기 → 다시 꽂기 | 뽑으면 신호등 꺼짐(=허가 없음), 꽂으면 1초마다 재연결 시도 후 복구 | 로그 `reconnected` | |
| [ ] F-7 | C 재시작 | 잠깐 `*_no_rtt` → 다시 확인 후 정상 | 기록 | |
| [ ] F-8 | IR 조명 끄기 | `too_dark` FAULT → 빨강 (또는 검출 저하 기록) | 기록 | |

---

## 4. 측정 항목과 기준

- **근거** 칸의 기준은 기존 실험·설정에서 가져왔다. **(잠정)** 은 근거 없이 이 문서에서 처음 정한 값, **(유도)** 는 설정값·실측값에서 계산했지만 여유 폭을 임의로 잡은 값이다. 둘 다 §8 목록에 있고, 측정 후 팀이 다시 정한다.
- 보드끼리 시계를 비교하지 않는다(E-17). **여러 Pi에 걸친 시간**(사람 등장 → 신호등)은 로그 시각으로 빼지 말고 **휴대폰 영상 하나에 사람과 신호등이 같이 찍히게** 해서 잰다.

| ID | 측정 | 방법 | 기준 | 근거 | A | B | RGB | D |
|---|---|---|---|---|---|---|---|---|
| M-1 | 왕복 시간 p99 | commbench analyze | ≤ 50 ms | EXP-012 C1 | | | | |
| M-2 | 수신 간격 최대 | commbench analyze | < 500 ms | EXP-012 C2, `node_timeout_ms` | | | | |
| M-3 | 유실률 | commbench analyze | 기록 (잠정 ≤ 1 %) | E-19 | | | | |
| M-4 | 추론 시간 p50 (320, 3스레드) | bench | ≤ 150 ms (유도) | EXP-005 (파이프라인 148 ms) | | | | — |
| M-5 | 모델 fps (실시간 실행 중) | 노드 metrics 로그 | ≥ 6 fps (유도) | EXP-005 (6.6) | | | | — |
| M-6 | `stale_frame` / `decision_stale` FAULT | 노드 로그, 10분 (잠정) | 0회 | E-08, `max_frame_age_ms` 500 | | | | — |
| M-7 | 온도 (30분 연속 후) | `vcgencmd measure_temp` | < 75 °C (잠정), `get_throttled` 새 비트 없음 | E-09 (80 °C에서 제한 시작) | | | | |
| M-8 | 빈 장면 밝기 / 프레임 차이 | camcheck 또는 노드 health 로그 | 기록 → `min_brightness`, `freeze_diff_threshold` 재설정 | EXP-004 | | | | — |
| M-9 | 빈 차에서 오탐 (OCCUPIED) | 10분 빈 장면 (잠정) | 0회 (잠정) | 가용성 | | | | — |
| M-10 | 사람 등장 → 빨강 | 휴대폰 영상 | ≤ 1.0 s (잠정) | EXP-009 0.25 s + 추론 시간 | | | | |
| M-11 | 사람 퇴장 → 초록 | 휴대폰 영상 | 기록 (참고: ≈ `clear_time_s` 3 s + 확인. 시뮬 4.5 s) | EXP-009 | | | | |
| M-12 | 노드 종료·랜선 뽑기 → 빨강 | 휴대폰 영상 / C 로그 | ≤ 0.6 s (C 판정, 유도), ≤ 1.0 s (신호등, 잠정) | EXP-009 0.52 s | | | | |
| M-13 | 복구 후 늦게 도착한 메시지 | C 로그 / commbench | 0개 | EXP-012 C3 | | | | |
| M-14 | C 종료 → D 빨강 | 휴대폰 영상 | ≤ 1.2 s (유도) | `stale_ms` 1000 + 하트비트 200 | — | — | — | |
| M-15 | D 종료 → ESP32 빨강 | 휴대폰 영상 | ≤ 0.6 s (유도) | EXP-006, 워치독 500 ms | — | — | — | |
| M-16 | 30분 무인 운용 중 `*_timeout`, `confirm_timeout` 횟수 | C 로그 | 기록 → 임계값 재결정 | E-19, E-23, E-24 | | | | |
| M-17 | 좌석·자세별 검출 | 격자 위치마다 사람을 두고 A·B·RGB 검출 여부 | 표로 기록. 셋 다 못 보는 곳 = E-22 | E-22 | | | | |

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
  - C: `status: <판정> (<이유>) | rx {...} | rejected {...}` (`metrics_interval_s`마다)
  - D: `state: ok / link_lost / connecting / bad_message`, `rx {...}`
  - D (ESP32): `ESP32 > GATE Y seq=.. (last sent: Y)`: 보낸 판정과 실제 신호등 상태가 같은지
  - 노드: FSM 상태 변화, FAULT 이유 (`stale_frame`, `frozen_frame`, `too_dark` 등)
- 끝나면 `logs/`, 녹화 영상, §4 표를 노트북으로 모은다 → EXPERIMENTS.md에 **EXP-013**으로 기록

**이상 동작 기록 양식** (특히 절대 기준 위반)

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
| RGB를 C 판정에 넣는가 | `hub.nodes`에 넣으면 A·B와 똑같이 다룬다: 차 밖에서 사람을 보면 OCCUPIED, RGB가 죽으면 UNKNOWN, EMPTY에는 RGB의 CLEAR + 확인 응답이 필요 | (가) 그대로 넣음 (가장 안전, 문 앞 행인에도 빨강) / (나) 1차 실기에서는 빼고 A·B만 판정, RGB는 화면 표시만 → 출입 FSM 설계 후 결정 |
| 노란불 | 펌웨어가 Y/N만 지원 → 확인 중 = 빨강 | 1차 실기는 빨강/초록만. 3색은 펌웨어 STATE별 출력 추가 후 (E-27) |
| D의 네트워크 | 미정 | 유선 권장 (D 화면·신호등이 Wi-Fi 끊김에 1초 만에 빨강이 됨) |

### 6-2. 증상별 문제 해결표

**네트워크·통신**

| 증상 | 원인 후보 | 확인 방법 | 조치 |
|---|---|---|---|
| C에서 모든 노드가 `*_timeout` | 노드의 `link.hub`가 127.0.0.1, C의 `bind`가 127.0.0.1, IP 틀림 | C에서 `ss -ulnp \| grep 5005` (0.0.0.0인지), `sudo tcpdump -ni any udp port 5005` (패킷이 오는지) | 설정 IP·bind 수정 |
| 한 노드만 `*_timeout` | 그 노드의 설정·네트워크 | 그 노드에서 `ping <C IP>`, tcpdump | 그 노드 설정 수정 |
| `*_no_rtt`가 계속됨 | C → 노드 방향이 안 감 (노드 `bind`가 127.0.0.1, `hub.nodes[].address`가 틀림) | 노드에서 `ss -ulnp`, `tcpdump udp port <노드 포트>` | 노드 bind `0.0.0.0`, C의 노드 주소 수정 |
| `rejected` 숫자가 늘어남 | Pi마다 코드 버전이 다름 (프로토콜·CRC 불일치), 노드 이름이 설정과 다름 | 5대 `git log -1`, C 로그의 rejected 이유 | 같은 커밋으로 맞춤, `link.node` 이름 확인 |
| UNKNOWN ↔ 정상이 계속 깜빡임 | Wi-Fi 공백 > 500 ms (절전 모드) | §3-1 commbench M-2 | 절전 끔, 유선, 그래도 안 되면 `node_timeout_ms` 재논의 (안전과 맞바꾸는 결정이라 혼자 바꾸지 않음) |
| "확인 중" ↔ `confirm_timeout` 반복 | 유실로 확인이 3초 안에 끝나지 않음 (E-23) | M-3 유실률, C 로그 | 네트워크 먼저. 그다음 `confirm_timeout_s` 재논의 |
| 시작 시 `startup failed: ... Address already in use` | 이전 프로세스가 아직 돌고 있음 | `ss -ulnp`, `ss -tlnp \| grep 8080` | 그 PID 종료. (주의: ssh로 `pkill -f`를 쓰면 ssh 명령 자신도 잡힌다) |

**출력 (C 상태 서버 · D)**

| 증상 | 원인 후보 | 확인 방법 | 조치 |
|---|---|---|---|
| D가 계속 `state: connecting` | `state_server.bind`가 127.0.0.1, D의 `server` 주소 틀림 | D에서 `curl -N http://<C IP>:8080/api/events` | bind `0.0.0.0:8080`, 주소 수정 |
| D가 `bad_message` | C와 D의 코드 버전이 다름 (계약 v1 불일치) | 두 Pi `git log -1` | 같은 커밋으로 |
| Chromium 빈 화면 / 404 | `web/screen/index.html` 없음 | `curl http://<C IP>:8080/` | 팀원 화면 파일 받기. 그 전에는 curl SSE로 대신 확인 |
| `serial port ... could not be opened` | 포트 이름 다름 (`ttyUSB0` / `ttyACM0`), 권한, 충전 전용 케이블 | `ls -l /dev/serial/by-id/`, `groups` (dialout 있는지), `dmesg \| tail` | 포트 이름 수정 (by-id 경로를 쓰면 바뀌지 않음), `sudo usermod -aG dialout $USER` 후 재로그인, 케이블 교체 |
| 판정은 EMPTY인데 신호등이 안 켜짐 | 펌웨어 핀이 `-1` | ESP32 로그 `GATE Y`가 나오는지 | 나오면 핀·배선 문제 → 핀 번호 넣고 재업로드 |
| 포트 열 때 1초쯤 빨강 | ESP32가 DTR/RTS로 리셋됨 | 로그 `ESP32 > BOOT` | 정상 동작 (안전 쪽) |
| 소리가 안 남 | 파일 없음, 출력 장치가 HDMI로 잡힘, 볼륨 0 | D 로그 `voice file missing`, `aplay -l`, `alsamixer` | 파일 이름 확인, 출력 장치 선택, `command` 옵션에 `-D <장치>` 추가 |
| 음성이 겹치거나 계속 반복 | `voice_gap_s`, `voice_repeat_s` 설정 | C 로그의 voice seq | 설정 조정 |

**카메라 · 모델 (카메라 Pi)**

| 증상 | 원인 후보 | 확인 방법 | 조치 |
|---|---|---|---|
| `cannot open webcam 0` (CSI 카메라) | cv2로는 CSI를 못 연다 | — | picamera2 Source 필요 (§1-1), 임시로 녹화 + `video` |
| `rpicam-hello`에서 카메라가 안 보임 | 리본 케이블 방향·체결, `/boot/firmware/config.txt`의 `camera_auto_detect=1` | `rpicam-hello --list-cameras`, `dmesg \| grep -i imx` | 케이블 재체결 (전원 끄고), 설정 확인 후 재부팅 |
| `import picamera2` 실패 (venv 안) | venv가 시스템 패키지를 못 봄 | `python -c "import picamera2"` | venv를 `--system-site-packages`로 다시 만듦 |
| `model weights not found: yoloModels/...` | ExitGuard 폴더 밖에서 실행했거나 `git pull` 전 | `pwd`, `ls yoloModels/` | ExitGuard 폴더에서 실행, `git pull` |
| `stale_frame` / `decision_stale` FAULT 반복 | CPU 부족: fps 너무 높음, 스레드 4, 과열 | 노드 metrics (모델 fps), `vcgencmd measure_temp` | 카메라 15 fps, 스레드 3, 팬 (EXP-005 기본 구성) |
| 가만히 있는 장면에서 `frozen_frame` | 임계값이 이 카메라에 안 맞음 (E-02) | 빈 장면 health 로그의 diff 값 | `freeze_diff_threshold`를 측정값 아래로, `freeze_frames: 15` |
| `too_dark` | IR 조명 꺼짐·방향, `min_brightness` | health 로그 bright 값 | 조명 확인, 측정값으로 재설정 |
| 사람이 있는데 검출 안 됨 (NoIR 흑백) | 모델이 IR 영상에 약함, conf 너무 높음, ROI 밖 | 녹화 영상을 노트북 viewer로 재생 | `conf_threshold`·`person_conf_low` 조정은 기록만 하고, 파인튜닝 데이터로 영상 보관 |
| 렌즈를 가렸는데 초록 | E-01 (미해결 1순위) | — | **절대 기준 위반으로 기록**. 시연 전 해결 과제 |

**Pi 공통**

| 증상 | 원인 후보 | 확인 방법 | 조치 |
|---|---|---|---|
| 점점 느려짐 | 과열 스로틀링 | `vcgencmd get_throttled` (0x0이 아니면 제한 발생) | 방열판·팬, 케이스 열기 |
| 갑자기 재부팅·USB 장치가 끊김 | 전원 부족 (특히 ESP32·카메라를 같이 단 Pi) | `vcgencmd get_throttled`의 저전압 비트, `dmesg` | 정격 어댑터 (5V 3A) |
| 로그 시각이 Pi마다 다름 | NTP 미동기 | `timedatectl` | 판정과 무관. 로그 비교할 때만 영향 → 시험 시작 시각을 따로 적는다 |

---

## 7. 실기 후 할 일

- [ ] 로그·영상·§4 표를 노트북으로 모으고 EXPERIMENTS.md에 **EXP-013 (실기 1차)** 으로 기록 (EXP-011 계획 대비 한 것 / 못 한 것)
- [ ] 측정값으로 다시 정할 임계값 목록을 팀에 올림: `node_timeout_ms`, `max_evidence_age_ms`, `confirm_timeout_s`, `confirm_frames`, `clear_time_s`, `clear_min_frames`, health 값, `stale_ms`(D)
- [ ] 이상 동작 기록(§5)을 이슈로 등록 (버그 템플릿)
- [ ] .22의 `/etc/sudoers.d/commbench-nft` 삭제 (통신 실험이 끝났으면)
- [ ] 다음 작업 정리: systemd 자동 시작(W4), 출입 FSM(RGB), 노란불 펌웨어(E-27), E-01 렌즈 가림 검사
- [ ] §8의 임의로 정한 값을 측정 결과와 비교해 팀에서 확정하거나 폐기

---

## 8. 이 문서에서 임의로 정한 것 (팀 확인 필요)

기존 실험(EXPERIMENTS)·결정(DECISIONS)·코드 설정값에 근거가 **없거나**, 근거는 있지만 **여유 폭을 임의로 잡은** 것들이다.
측정 전까지는 "이 값으로 일단 판단해 본다"는 뜻이고, 확정값이 아니다. 코드 설정값(`node_timeout_ms` 등)은 하나도 바꾸지 않았다.

### 8-1. 측정 기준값

| # | 항목 | 정한 값 | 종류 | 왜 이 값인가 | 확정 방법 |
|---|---|---|---|---|---|
| 1 | M-3 유실률 | ≤ 1 % | 잠정 | 근거 없음. 보고 200 ms 간격에서 1 %면 20초에 1개 정도라 `*_timeout`(연속 유실 필요)으로 이어지기 어렵다고 봄 | M-16의 `*_timeout` 횟수와 같이 보고 결정 (E-19) |
| 2 | M-4 추론 p50 | ≤ 150 ms | 유도 | EXP-005 파이프라인 실측 148 ms를 그대로 상한으로 씀 | 실제 카메라 부하에서 다시 측정 |
| 3 | M-5 모델 fps | ≥ 6 fps | 유도 | EXP-005 실측 6.6 fps에서 내림 | 〃 |
| 4 | M-6 측정 시간 | 10분 | 잠정 | 근거 없음. 실기 시간 안에서 할 수 있는 길이 | 30분 무인 운용(M-16)으로 대체 가능 |
| 5 | M-7 온도 | 30분 후 < 75 °C | 잠정 | Pi 4는 80 °C에서 클럭 제한이 시작되므로 5 °C 여유를 둠. 30분은 EXP-011 무인 운용 시간에 맞춤 | 장시간 정상상태 온도 측정 (E-09) |
| 6 | M-9 빈 차 오탐 | 10분 동안 0회 | 잠정 | 근거 없음. 가용성 기준이라 팀이 허용 횟수를 정해야 함 | 팀 결정 |
| 7 | M-10 사람 등장 → 빨강 | ≤ 1.0 s | 잠정 | EXP-009 판정 0.25 s + 추론·전송·ESP32 몫을 대략 더함. 계산 근거 없음 | 실측 분포를 보고 팀 결정 |
| 8 | M-12 C 판정 | ≤ 0.6 s | 유도 | EXP-009 실측 0.52 s에서 올림 | 실측 |
| 9 | M-12 신호등 | ≤ 1.0 s | 잠정 | C 판정 0.6 s + C→D→ESP32 경로 여유. 계산 근거 없음 | 실측 |
| 10 | M-14 C 종료 → D 빨강 | ≤ 1.2 s | 유도 | `stale_ms` 1000 + D 하트비트 200 (설계상 최악값) | 실측 |
| 11 | M-15 D 종료 → ESP32 빨강 | ≤ 0.6 s | 유도 | 워치독 500 ms + 100 ms 여유 (EXP-006은 "약 0.5초"만 기록) | 실측 |

### 8-2. 설정·구성

| # | 항목 | 정한 것 | 이유 | 확인할 사람 |
|---|---|---|---|---|
| 12 | RGB 노드 UDP 포트 | 5008 | A 5006, B 5007 다음 번호. `node_rgb.yaml`이 없어 임시로 정함 | 설정 파일 만들 때 확정 |
| 13 | C·D 연결 방식 | 유선 권장 | EXP-012 Wi-Fi C1 불통과, D는 C 메시지가 1초 끊기면 빨강 | 팀 (장비·배치 제약) |
| 14 | 1차 실기 신호등 | 빨강/초록만 확인 | 펌웨어가 노랑을 지원하지 않음 (E-27) | 팀 (3색 펌웨어 일정) |
| 15 | 음성 파일 | 녹음 없으면 임시 소리로 이름만 맞춤 | 출력 경로 확인이 목적 | 화면·음성 담당 |

### 8-3. 진행 방식

| # | 항목 | 정한 것 | 이유 |
|---|---|---|---|
| 16 | 성공 기준 3단계 | 최소 / 목표 / 추가 (§0) | 한 번의 실기에서 다 못 할 경우 우선순위를 미리 정하기 위함 |
| 17 | 연결 순서 | 네트워크 → C+D → 카메라 1대 → 3대 → 전체 → 고장 시연 (§3) | 문제가 생겼을 때 어느 구간인지 바로 알기 위함 |
| 18 | 고장 시연 항목 | F-1~F-8 (§3-6). F-2 랜선 뽑는 시간 5초 | STRATEGY §2-① 고장 시연을 실기 장비에 맞춰 고름. 5초는 EXP-012 F1과 비슷하게 잡음 |
| 19 | 좌석·자세 목록 | M-17 표의 7개 위치 | 카니발 배치안 기준으로 임의로 고름. E-22 격자 시험의 첫 판 |
| 20 | 실험 번호 | EXP-013 (실기 1차) | 다음 빈 번호 |
| 21 | 로그 파일 이름 | `logs/<pi>_<시각>.log` | 5대 로그를 나중에 맞춰 보기 위함 |
