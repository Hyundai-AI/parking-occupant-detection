# 출력 Pi(D) 실행: 화면 + 음성 + 신호등 LED

출력 Pi(D)는 판정하지 않고, 판정 Pi(C)가 정한 내용을 **라즈베리파이 디스플레이 · USB 스피커 · 신호등 LED(GPIO)로 동시에** 출력합니다. 신호등은 기본이 Pi D GPIO LED이고, ESP32 신호등은 `--light esp32 --light-port /dev/ttyUSB0`로 고를 수 있습니다. 규격은 [docs/UI_SCREEN.md](../../docs/UI_SCREEN.md)를 따릅니다.

| 파일 | 역할 |
|---|---|
| `app_kiosk.py` | 실행기. 화면을 전체화면으로 띄우고(PyQt5), 음성·LED 출력 프로그램을 자식 프로세스로 함께 띄운다. C에 연결할 수 없으면 빨간 화면 + 2초마다 재시도 |
| `output_runner.py` | 음성·LED 출력 프로그램(`python -m psafe --config`)을 설정·실행·감시. 죽으면 3초 뒤 재시작하고 그동안 LED 빨강 유지, 실행기가 끝나면 같이 끝남 |
| `start_kiosk.sh` | 부팅 시 자동 실행 스크립트 (비정상 종료 시 재시작, 두 번 실행 방지) |
| `install_autostart.sh` | 자동 실행 등록 (데스크톱 자동 로그인 · 화면 꺼짐 끔 · 볼륨 저장 포함) |
| `kiosk.env` | 설치 때 생김(git 제외). C 주소 · LED 핀 · 추가 옵션 |

```
            [Pi C] 판정 → 출력 FSM → /api/events (200 ms마다, 상태 JSON v1)
                                        │
        ┌───────────────────────────────┴───────────────────────────────┐
[Pi D]  app_kiosk.py (화면)                     출력 프로그램 (자식 프로세스)
        display 블록 → 디스플레이                  voice 블록  → USB 스피커 (voice.seq가 바뀔 때 1번)
                                                 signal 블록 → 신호등 LED (GPIO, src/psafe/ui/gpio_led.py)
```

세 출력 모두 **같은 메시지**를 받아 각자 바로 출력하므로 같은 판정을 같은 때 냅니다(PC 측정 차이 0.1초 이내). C와 연결이 끊기면 셋 다 1초 뒤 스스로 빨강 + "연결이 끊겼습니다"로 바뀝니다.

## 신호등 LED 배선

| 색 | BCM (기본) | 헤더 핀 번호 | 켜지는 때 |
|---|---|---|---|
| 빨강 | GPIO17 | 11 | 판단 불가 · 운행 불가 · 시작 중 · 연결 끊김 · 종료 |
| 노랑 | GPIO27 | 13 | 확인 중 · 사람 있음 |
| 초록 | GPIO22 | 15 | 비었음 확인 (판정 EMPTY일 때만) |
| GND | — | 9 또는 14 | |

`GPIO 핀 → 저항(220~330 Ω) → LED 긴 다리(+)`, `LED 짧은 다리(−) → GND`. 항상 **한 색만** 켜집니다. 핀을 바꾸려면 `--led-pins 빨강,노랑,초록`(BCM). 모의 운행 허가 출력(릴레이 등)이 있으면 `--permit-pin`으로 지정하면 초록(EMPTY)일 때만 켜집니다.

**LED 안전 동작:** 켜자마자 빨강 → C가 보낸 색을 따름 → 메시지가 1초 넘게 없거나 규격이 어긋나면 빨강 → 출력 프로그램이 0.5초 넘게 멈추면 빨강(내부 워치독) → 출력 프로그램이 죽으면 다시 뜰 때까지 실행기가 빨강 유지 → 종료할 때 빨강.

**ESP32 대비 약점:** ESP32는 별도 칩의 워치독이 있어 Pi가 통째로 멈춰도 500 ms 뒤 빨강이 됐습니다. GPIO 직접 구동은 **Pi D 자체가 멈추거나 전원이 나가면** 마지막 LED 상태가 남을 수 있습니다. 모의 인터록 프로토타입이므로 받아들이되, 실제 설비 연동에는 별도 하드웨어 워치독이 필요합니다.

## 설치 (Pi D, 한 번)

```bash
sudo apt install -y python3-pyqt5 python3-pyqt5.qtwebengine fonts-noto-cjk \
                    python3-numpy python3-yaml python3-gpiozero python3-lgpio alsa-utils
aplay assets/voice/confirmed.wav  # USB 스피커 확인 (안 들리면 아래 '스피커 선택')
```

**스피커 선택:** USB 스피커가 기본 출력이 아니면 `aplay -l`로 카드 번호를 확인하고, 작업 표시줄 소리 아이콘(오른쪽 클릭)에서 USB 장치를 고르거나 `~/.asoundrc`에 기본 카드를 지정합니다.

## 스피커 소리가 작을 때

스피커 자체 볼륨을 최대로 해도 작으면, 소리가 스피커에 닿기 전 단계에서 줄어든 것입니다. 위에서부터 확인합니다.

```bash
# 1) Pi의 USB 오디오 볼륨 (기본값이 50~70%인 경우가 많음). 컨트롤 이름은 장치마다 다름(PCM·Speaker·Headphone)
amixer -c Device scontrols
amixer -c Device sset PCM 100% unmute        # 위 목록의 이름으로. 없으면 Speaker 등
alsamixer -c Device                          # 화면으로 확인 (MM = 음소거, M 키로 해제)
sudo alsactl store                           # 재부팅 후에도 유지

# 2) ~/.asoundrc 없이 데스크톱 오디오(PipeWire)를 거치는 경우
wpctl get-volume @DEFAULT_AUDIO_SINK@
wpctl set-volume @DEFAULT_AUDIO_SINK@ 1.0
```

3) **음성 파일 음량:** TTS 원본은 약 -22 LUFS로 작습니다. `assets/voice/`는 작은 스피커용으로 다듬은 파일(약 -12 LUFS, +10 dB, 피크 -1 dBFS 안쪽)입니다. 다시 만들 때는 ffmpeg가 있는 PC에서 `python -m psafe.tools.make_voice`(자동으로 다듬음).

4) **하드웨어:** USB 전원만 쓰는 소형 스피커는 앰프 출력이 1~3 W 정도로 한계가 있습니다. 위 3단계 뒤에도 작으면 별도 전원을 쓰는 스피커(또는 USB 사운드카드 + 앰프 내장 스피커)로 바꿉니다. Pi의 3.5 mm 단자(card 0)는 라인 레벨이라 앰프 없는 스피커에는 더 작습니다.

## 실행

```bash
# Pi C: 판정 + 상태 서버 (config/hub_c.yaml의 state_server bind를 0.0.0.0:8080으로)
python -m psafe --config config/hub_c.yaml

# Pi D: 화면 + 음성 + LED (명령 하나)
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080

# 판정 Pi 없이 화면만 시연 (키 1~7, 0 = 수신 중단). 음성·LED는 나오지 않음
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --demo --windowed
```

| 옵션 | 뜻 |
|---|---|
| `--server` | 판정 Pi(C) 주소. 화면·음성·LED가 **같은 주소**를 씁니다 |
| `--light led` | 신호등: `led`=GPIO LED(Pi 기본), `mock`=로그만(PC 기본), `esp32`=ESP32 시리얼(`--light-port` 필요) |
| `--led-pins 17,27,22` | LED BCM 핀 빨강,노랑,초록 |
| `--permit-pin` | 모의 운행 허가 출력 핀 (선택) |
| `--voice command` | 음성 재생기: `command`=aplay(Pi 기본), `winsound`(Windows PC), `log`(소리 없이 로그) |
| `--voice-dir` | 음성 파일 폴더 (기본 `assets/voice`) |
| `--no-output` | 화면만 (음성·LED를 따로 실행할 때) |
| `--testkeys` | Pi D 키보드의 숫자 키를 C 시험 서버로 보냄 (실제 판정 Pi에서는 효과 없음) |
| `--timing` | 화면·LED·음성이 바뀐 시각을 로그에 남김 (`sync_report`용) |
| `--windowed` · `--debug` · `--hide-cursor` | 일반 창 · 카메라별 상태 줄 · 커서 숨김 |

종료 ESC, 새로고침 Ctrl+R. 실행기를 끄면 음성·LED 프로그램도 같이 꺼지고 LED는 빨강으로 정리됩니다.

## 실기 종합 시험: Pi C(시험 서버) → Pi D(화면·음성·LED)

Pi C에서 **출력 상태 8종을 숫자 키로 골라** 보내고, Pi D가 실제 경로(HTTP/SSE)로 받아 출력하는지 확인합니다. Pi C에는 판정 대신 시험 서버를 띄웁니다.

```bash
# Pi C (저장소 폴더, sudo apt install -y python3-numpy python3-yaml)
PYTHONPATH=src python3 -m psafe.tools.fake_states --bind 0.0.0.0:8080
#   1 STARTING  2 CONFIRMED  3 CHECKING  4 OCCUPIED  5 OCCUPIED_BLOCKED  6 UNKNOWN  7 SHUTDOWN  8 IDLE
#   0 송신 멈춤/재개   a 자동 순환(4초)   q 종료

# Pi D: --timing으로 화면·LED·음성이 바뀐 시각을 남김
curl -s http://<C IP>:8080/api/state | head -c 100; echo        # 연결 확인
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://<C IP>:8080 --timing 2>&1 | tee /tmp/d.log
# (시험 후 ESC)
PYTHONPATH=src python3 -m psafe.tools.sync_report /tmp/d.log      # 화면 대비 LED·음성 시차 표
```

| 키 | 출력 상태 | 화면 · LED | 음성 |
|---|---|---|---|
| 1 | STARTING | 빨강 "확인할 수 없습니다 / 시스템을 시작하는 중입니다" | (없음) |
| 2 | CONFIRMED | 초록 "확인이 끝났습니다" (검사 완료, 운행 허가) | confirmed |
| 3 | CHECKING | 노랑 "확인 중입니다" | checking |
| 4 | OCCUPIED | 노랑 "차량 안에 사람이 있습니다" + 요청 카드 | occupied |
| 5 | OCCUPIED_BLOCKED | 빨강 "운행할 수 없습니다" | blocked |
| 6 | UNKNOWN | 빨강 "확인할 수 없습니다" | unknown |
| 7 | SHUTDOWN | 빨강 "확인할 수 없습니다 / 시스템이 멈췄습니다" | (없음) |
| 8 | IDLE | 초록 "대기 중입니다" (차 진입 전, 운행 허가) | (없음) |
| 0 | 송신 멈춤 | 1초 뒤 빨강 "화면 연결 끊김" | link_lost |

시험 서버는 키를 누를 때마다 음성을 바로 냅니다(실제 출력 FSM의 `voice_gap_s` 간격 없음). PC 측정(가짜 LED·로그 음성): 화면 대비 LED·음성 차이 평균 10 ms 이내.

## Pi C 없이 Pi D에서 시험

판정 규칙([FSM_FLOW.md](../../docs/FSM_FLOW.md) §3 판정 표 ①~⑥)까지 확인하려면 **가짜 카메라 노드 + 실제 판정 코드**를 Pi D에서 띄웁니다. 창 두 개:

```bash
PYTHONPATH=src python3 -m psafe.tools.fake_nodes                      # 창 A: 노드 A·B 흉내 + 실제 Aggregator
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://127.0.0.1:8080   # 창 B: 화면 + 음성 + LED
```

창 A의 키: `1` 정상(④→⑤) · `2` VERIFYING(③) · `3` 사람(①) · `4` 무응답(②) · `5` FAULT(②) · `6` INIT(②) · `7` 근거 오래됨(②) · `8` 재확인 fault(⑥) · `9` 재확인 무응답(④ 3초→⑥) · `p` 사람+무응답(① 우선) · `0` 송신 멈춤. 판정을 직접 고르는 `psafe.tools.fake_hub`도 같은 방식으로 씁니다.

## 음성이 화면보다 늦게 나오는 경우

판정 Pi(C)의 출력 FSM은 **더 위험한 쪽**(초록 → 노랑 → 빨강)으로 바뀔 때는 바로 말하고, **풀어지는 쪽**으로 바뀔 때는 마지막 음성에서 `voice_gap_s`(기본 3초)가 지난 뒤 말합니다(음성이 겹치지 않게, UI_SCREEN §3.2). 화면과 LED는 항상 바로 바뀝니다. 모든 전환에서 음성까지 맞추려면 C의 `config/hub_c.yaml`에서 `voice_gap_s: 0`(대신 빠르게 바뀔 때 앞 음성이 끊길 수 있음).

## 부팅 시 자동 실행 (전원만 넣으면 화면 · 음성 · LED)

Pi C에도 자동 실행을 설치합니다([deploy/pi_c/README.md](../pi_c/README.md)). 그다음 Pi D에서 한 번:

```bash
cd ~/parking-occupant-detection && git pull
bash deploy/pi_d/install_autostart.sh                      # C 주소 기본 http://192.168.20.42:8080
sudo reboot
```

설치 스크립트가 하는 일: `~/.config/autostart/exitguard-screen.desktop` 등록(예전 `app_kiosk` 자동 실행 항목은 `.disabled`로 끔) · `kiosk.env` 작성 · 데스크톱 자동 로그인 · 화면 꺼짐 끔 · 지금 스피커 볼륨 저장(`alsactl store`). **볼륨을 먼저 원하는 만큼 올려 둔 뒤** 실행하세요.

**켜지는 순서:** 전원 → 데스크톱 자동 로그인 → 빨간 화면 "연결 중"(LED 빨강) → C의 서버가 응답하는 순간(최대 약 2초 간격 재시도) 화면 · LED · 음성이 C의 상태로 바뀜. C를 나중에 켜도, C를 껐다 켜도 같은 방식으로 따라옵니다.

**설정 바꾸기:** `deploy/pi_d/kiosk.env`

```bash
PSAFE_SCREEN_URL=http://192.168.20.42:8080   # C 주소 (다른 망이면 바꿈)
PSAFE_LED_PINS=17,27,22
PSAFE_KIOSK_ARGS="--timing --testkeys"       # 시험 서버 기간 기본. 실제 판정(Pi C hub 모드)에서는  PSAFE_KIOSK_ARGS="--timing"
```

바꾼 뒤 `pkill -f app_kiosk.py`(3초 뒤 새 설정으로 다시 뜸) 또는 재부팅.

로그: `tail -f recordings/kiosk.log` (`--timing` 줄은 `sync_report`로 바로 분석 가능). 끄기: `pkill -f start_kiosk.sh; pkill -f app_kiosk.py` (음성·LED도 같이 꺼지고 LED 빨강). 해제: `bash deploy/pi_d/install_autostart.sh remove`.
