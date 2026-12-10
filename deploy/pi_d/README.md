# 출력 Pi(D) 실행: 화면 + 음성 + 신호등 LED

출력 Pi(D)는 판정하지 않고, 판정 Pi(C)가 정한 내용을 **라즈베리파이 디스플레이 · USB 스피커 · 신호등 LED(GPIO)로 동시에** 출력합니다. 신호등은 Pi D GPIO LED입니다. 규격은 [docs/UI_SCREEN.md](../../docs/UI_SCREEN.md)를 따릅니다.

| 상태 | 현장 위저드 기능 |
|---|---|
| 구현됨(PR #33) | C가 제공한 화면의 `web/screen/app.js` `renderWizard()`·`requestWizard()`가 분석 시작 터치, 경고 화면의 하차했습니다(`exited`), 차량 번호 입력(`proceed`·`inbound`)을 전달합니다. 관리자 초기화(`admin_reset`)는 화면이 아니라 관리 도구 `deploy/run.sh reset`으로 보냅니다. 결과는 C의 SSE로 갱신합니다. |
| 구현됨(PR #33) | `requestSos()`는 `POST /api/sos`를 보냅니다. 위저드 활성 시 `ui/state_server.py`의 `do_POST()`에서 접수하고 `hub/wizard.py`의 `WizardFSM.handle()`이 관리자 호출 상태로 전환합니다. 위저드 비활성 시 HTTP 501입니다. |
| 구현 전 | 실제 관리자 통지·수신 확인 및 관리자 초기화 인증은 후속 항목입니다. |
| 범위 밖(팀 결정) | 차량 번호 입력 시 근거 재검증과 `SAFE`·`INBOUND` 중 재진입 감지는 판정 범위 밖입니다(DEC-013·014). |

현장 위저드 흐름과 시험 기준은 [SCENARIOS.md](../../docs/SCENARIOS.md)를 봅니다.

| 파일 | 역할 |
|---|---|
| `app_kiosk.py` | 실행기. 화면을 전체화면으로 띄우고(PyQt5), 음성·LED 출력 프로그램을 자식 프로세스로 함께 띄운다. C에 연결할 수 없으면 빨간 화면 + 2초마다 재시도 |
| `output_runner.py` | 음성·LED 출력 프로그램(`python -m psafe --config`)을 설정·실행·감시. 자식 종료를 감지하면 LED 빨강 유지를 시도하고 3초 뒤 재시작, 실행기가 끝나면 같이 끝남 |
| `start_kiosk.sh` | 예전 부팅 자동 실행 스크립트 (비정상 종료 시 재시작, HDMI 복제 없음). 현장은 `deploy/autostart` 사용 |

```
            [Pi C] 위저드 판정 → 출력 FSM → /api/events (200 ms마다, 상태 JSON v1)
                                        │
        ┌───────────────────────────────┴───────────────────────────────┐
[Pi D]  app_kiosk.py (화면)                     출력 프로그램 (자식 프로세스)
        display·wizard → 디스플레이             voice 블록  → USB 스피커 (voice.seq가 바뀔 때 1번)
                                                 signal 블록 → 신호등 LED (GPIO, src/psafe/ui/gpio_led.py)
```

화면과 출력 프로그램은 같은 SSE 상태를 각각 받습니다. D 화면은 위저드 버튼과 별도 SOS를 C로 POST합니다. 마지막 유효 수신부터 1초를 넘기면 다음 갱신 틱에서 화면·신호등을 빨강으로 바꿉니다. 출력 프로그램은 무수신이나 규격 오류에 `link_lost`를 한 번 요청합니다. 화면 장애 중에는 위저드 패널을 숨깁니다. 상단 SOS는 별도 버튼입니다.

## 신호등 LED 배선

| 색 | BCM (기본) | 헤더 핀 번호 | 켜지는 때 |
|---|---|---|---|
| 빨강 | GPIO17 | 11 | 위저드 사람 감지·관리자 호출(`WARNING`·`ALERT`·`MANAGER`), 시작 중·연결 끊김·종료 |
| 노랑 | GPIO27 | 13 | 위저드 분석 중(`ANALYZING`) |
| 초록 | GPIO22 | 15 | 위저드 `SAFE`(허가 없음)·`INBOUND`(번호 입력 뒤 모의 허가) |
| GND | — | 9 또는 14 | |

`GPIO 핀 → 저항(220~330 Ω) → LED 긴 다리(+)`, `LED 짧은 다리(−) → GND`. 정상 출력 상태에서는 한 색을 유지합니다. 빨강 전환 때는 빨강을 먼저 켜고 다른 색을 끕니다. 핀을 바꾸려면 `--led-pins 빨강,노랑,초록`(BCM). 모의 운행 허가 출력은 `--permit-pin`으로 지정하며, 초록과 `signal.permit: true`를 모두 확인합니다.

**LED 안전 동작:** 시작 시 빨강을 켭니다. 무수신 1초 초과 또는 규격 오류 뒤 다음 출력 틱에서 빨강으로 바꿉니다. 내부 감시 스레드는 100 ms마다 확인하며, 출력 갱신이 500 ms를 넘겨 멈추면 빨강을 요청합니다. 키오스크 실행기는 500 ms마다 자식 종료를 확인하고, 감지 뒤 `RedHold`로 빨강 유지를 시도합니다.

**GPIO 직접 구동의 범위:** Pi D 전체가 멈추면 마지막 색이 남을 수 있고, 전원이 차단되면 LED가 꺼질 수 있습니다.

## 설치 (Pi D, 한 번)

```bash
sudo apt install -y python3-pyqt5 python3-pyqt5.qtwebengine fonts-noto-cjk \
                    python3-numpy python3-yaml python3-gpiozero python3-lgpio alsa-utils
deploy/setup_venv.sh d           # 가상환경 ~/psafe-venv 준비 (처음 한 번)
aplay assets/voice/confirmed.wav  # USB 스피커 확인 (안 들리면 아래 '스피커 선택')
PYTHONPATH=src python3 -m psafe.tools.voice_check   # 위저드 음성 전부 재생 + 끊고 바로 다음 재생 점검 (마지막 줄 OK)
```

**스피커 선택:** USB 스피커가 기본 출력이 아니면 `aplay -l`로 카드 번호를 확인하고, 작업 표시줄 소리 아이콘(오른쪽 클릭)에서 USB 장치를 고르거나 `~/.asoundrc`에 기본 카드를 지정합니다.

## 실행

```bash
# Pi C: 현장 위저드 + 상태 서버 (config/field/hub_c.yaml의 노드 IP 자리표시자 설정 후)
python -m psafe --config config/field/hub_c.yaml

# Pi D: 화면 + 음성 + LED (명령 하나)
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080

# 판정 Pi 없이 화면만 시연 (자동 모드 1~7, 위저드 `a q g w e r f t u o`, 0 = 수신 중단). 음성·LED는 나오지 않음
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --demo --windowed
```

| 옵션 | 뜻 |
|---|---|
| `--server` | 판정 Pi(C) 주소. 화면·음성·LED가 **같은 주소**를 씁니다 |
| `--light led` | 신호등: `led`=GPIO LED(Pi 기본), `mock`=로그만(PC 기본) |
| `--led-pins 17,27,22` | LED BCM 핀 빨강,노랑,초록 |
| `--permit-pin` | 모의 운행 허가 출력 핀 (선택) |
| `--voice command` | 음성 재생기: `command`=aplay(Pi 기본), `winsound`(Windows PC), `log`(소리 없이 로그) |
| `--voice-dir` | 음성 파일 폴더 (기본 `assets/voice`) |
| `--no-output` | 화면만 (음성·LED를 따로 실행할 때) |
| `--windowed` · `--debug` · `--hide-cursor` | 일반 창 · 카메라별 상태 줄 · 커서 숨김 |

종료는 ESC, 새로고침은 Ctrl+R입니다. 정상 종료 과정에서 출력 프로그램은 허가를 내리고 빨강을 요청합니다. 프로세스 종료 후 GPIO 핀 상태는 보드와 라이브러리에 따라 달라질 수 있습니다.

## HDMI 모니터에 같은 화면 띄우기 (7인치 터치스크린 + HDMI 복제)

7인치 터치스크린(DSI)으로 조작하고, HDMI 모니터에는 같은 화면을 보여 주기만 한다. 라즈베리파이 OS 데스크톱(Wayland, labwc)에는
화면 복제 기능이 없어 `wl-mirror`를 쓴다.

```bash
sudo apt install -y wl-mirror      # 한 번 (인터넷 필요)
deploy/run.sh d                    # 또는 psafe. DSI·HDMI가 둘 다 켜져 있으면 저절로 복제한다
```

- `deploy/run.sh d`는 아래 순서로 띄운다 (2026-12-10 실기에서 정함). 자동 실행(데스크톱)도 같은 길을 탄다.
  1. `mirror.sh plan`: 터치스크린과 HDMI가 둘 다 켜져 있는지 본다. 부팅 직후 HDMI 케이블은 꽂혔는데 아직 안 켜졌으면 최대 10초 기다린다(`PSAFE_D_HDMI_WAIT`).
  2. `mirror.sh hide`: HDMI를 잠시 끈다. 이때 TV는 몇 초 꺼진다.
  3. 터치스크린 하나만 있는 상태에서 키오스크를 띄운다 → 키오스크가 터치스크린에 고정된다(`app_kiosk.py --screen`, `PSAFE_KIOSK_SCREEN`).
  4. 12초 뒤(`PSAFE_D_MIRROR_DELAY`) `mirror.sh show`: HDMI를 터치스크린 오른쪽에 다시 켜고 `wl-mirror --fullscreen-output <HDMI> <DSI>`로 복제한다.
  - 왜: HDMI를 켠 채 키오스크를 띄우면 화면 배치(HDMI가 0,0)에 따라 데스크톱이 키오스크를 HDMI에 붙였다(7인치에는 바탕화면만 보임).
  - 키오스크가 12초 안에 꺼지면 복제 없이 HDMI만 다시 켠다. 키오스크가 끝나면 그 실행이 띄운 복제도 끈다.
- 복제할 때는 키오스크를 XWayland(`QT_QPA_PLATFORM=xcb`)로 띄운다. Qt5가 Wayland로 뜨면 창을 터치스크린으로 보낼 수 없어 HDMI에 뜬다. 데스크톱 환경이 미리 넣어 둔 `QT_QPA_PLATFORM` 값도 이때는 `xcb`로 덮어쓴다(실행 로그에 바꾼 값이 찍힘). 다른 값을 꼭 써야 하면 `PSAFE_KIOSK_QPA`로 준다.
- HDMI 쪽은 비율을 지켜 확대한다(터치스크린 800×480 → 1920×1080 모니터 양옆에 검은 띠). 화면 안의 동작(자주 묻는 질문 창, 번호 입력 중 숫자)도 그대로 보인다.
- wl-mirror가 없거나, 모니터나 터치스크린 중 하나만 꽂혀 있으면 예전처럼 기본 화면에 키오스크만 띄운다.
- 끄기: `PSAFE_D_MIRROR=off deploy/run.sh d`. HDMI 출력 이름 지정: `PSAFE_D_MIRROR=HDMI-A-2`.
- 터치 위치가 어긋나면(누른 곳과 다른 곳이 눌림) 터치가 두 화면 전체에 걸쳐 있는 것이다. labwc 설정(`~/.config/labwc/rc.xml`)에서 터치를 `DSI-1`에 묶는다.
- 복제 로그: `/run/user/1000/psafe-wl-mirror.log`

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

> 이 8종은 **위저드를 끈 이전 모드**(`config/hub_c.yaml`)의 출력 상태다. 아래 "운행 허가"도 그 모드 기준이다. 현장 위저드(`config/field/hub_c.yaml`)에서는 차량 번호를 입력한 뒤의 `INBOUND`에서만 허가한다([FSM_FLOW.md](../../docs/FSM_FLOW.md) 위저드 용어표).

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

위저드 입력과 판정을 Pi D에서 시험하려면 모의 카메라 노드 A·B·RGB와 실제 C 코드를 띄웁니다. 키와 Wi-Fi 지연 옵션은 [UI_SCREEN.md §6](../../docs/UI_SCREEN.md#6-실행)에 있습니다. 창 두 개에서 실행합니다.

```bash
PYTHONPATH=src python3 -m psafe.tools.fake_wizard                           # 창 A: 모의 노드 + 실제 위저드
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://127.0.0.1:8080   # 창 B: 화면 + 음성 + LED
```

자동 재확인 모드의 판정은 `psafe.tools.fake_nodes`, 판정을 직접 고르는 시험은 `psafe.tools.fake_hub`로 확인할 수 있습니다. 이 시험은 위저드와 별도로 실행합니다. [FSM_FLOW.md](../../docs/FSM_FLOW.md)

## 음성이 화면보다 늦게 나오는 경우

위저드(현장)에서는 단계가 바뀌는 즉시 음성을 요청하므로 화면과 같이 나옵니다(모의 시험에서 화면·음성 모두 C 전환 뒤 0.05초 안. 실기는 aplay 시작·ALSA 버퍼만큼 더). 음성이 늦거나 끊기면 `voice_check`의 2번 항목을 봅니다. 아래는 자동 모드 규칙입니다. 판정 Pi(C)의 출력 FSM은 음성이 지정된 더 엄격한 상태로 바뀌면 즉시 재생을 요청합니다. 음성이 지정된 상태로 풀리거나 같은 수준으로 바뀌면 `voice_gap_s`(기본 3초) 간격을 둡니다. 화면과 LED는 상태 수신 시 바로 바뀝니다. 재연결 뒤에는 현재 음성이 다시 나올 수 있습니다. [UI_SCREEN.md §3.2](../../docs/UI_SCREEN.md#32-출력-fsm-판정--화면음성신호등-python이-정함)

## 부팅 시 자동 실행

**현장 방식 (2026-12-08~):** 데스크톱 자동 로그인을 켠 뒤 저장소 폴더에서 `deploy/autostart/install.sh d 192.168.20.221`로 등록한다. 현장 주소일 때만 `deploy/run.sh d`와 같은 길(HDMI 복제 포함)로 띄운다. 해제는 `deploy/autostart/install.sh --remove`. [자동 실행 안내](../autostart/README.md)

이 방식으로 등록했다면 아래 예전 방식의 `~/.config/autostart/exitguard-screen.desktop`은 지운다(둘 다 있으면 키오스크가 두 번 뜬다). 아래는 예전 방식 기록이다.

`start_kiosk.sh`의 기본 C 주소는 `http://192.168.20.100:8080`입니다. 실기 C 주소는 `192.168.20.42`입니다. 등록할 때 `PSAFE_SCREEN_URL`로 지정합니다. [현장 구성·IP](../../docs/COMM_PROTOCOL.md#2-현장-구성-2026-12-08)

Pi D의 저장소 루트에서 실행합니다.

```bash
chmod +x deploy/pi_d/start_kiosk.sh
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/exitguard-screen.desktop << EOF
[Desktop Entry]
Type=Application
Name=ExitGuard Screen
Exec=/usr/bin/env PSAFE_SCREEN_URL=http://192.168.20.42:8080 "$(pwd)/deploy/pi_d/start_kiosk.sh"
X-GNOME-Autostart-enabled=true
EOF
```

자동 실행 등록 전에 `PSAFE_SCREEN_URL=http://192.168.20.42:8080 bash deploy/pi_d/start_kiosk.sh`로 연결을 확인할 수 있습니다.

로그: `recordings/kiosk.log`. 끄기: `pkill -f start_kiosk.sh; pkill -f app_kiosk.py` (음성·LED 프로그램도 같이 꺼짐).
