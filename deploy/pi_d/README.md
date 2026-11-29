# 출력 Pi(D) 실행: 화면 + 음성 + 신호등

출력 Pi(D)는 판정하지 않고, 판정 Pi(C)가 정한 내용을 **화면(터치스크린)·음성(스피커)·신호등(ESP32)으로 동시에** 출력합니다. 규격은 [docs/UI_SCREEN.md](../../docs/UI_SCREEN.md)를 따릅니다.

| 파일 | 역할 |
|---|---|
| `app_kiosk.py` | 실행기. 화면을 전체화면으로 띄우고(PyQt5), 음성·신호등 출력 프로그램을 자식 프로세스로 함께 띄운다. C에 연결할 수 없으면 빨간 화면 + 2초마다 재시도 |
| `output_runner.py` | 음성·신호등 출력 프로그램(`python -m psafe --config`)을 설정·실행·감시(죽으면 3초 뒤 재시작, 실행기가 끝나면 같이 끝남) |
| `start_kiosk.sh` | 부팅 시 자동 실행 스크립트 (비정상 종료 시 재시작) |

```
            [Pi C] 판정 → 출력 FSM → /api/events (200 ms마다, 상태 JSON v1)
                                        │
        ┌───────────────────────────────┴───────────────────────────────┐
[Pi D]  app_kiosk.py (화면)                          출력 프로그램 (자식 프로세스)
        display 블록 → 받는 즉시 화면                   voice 블록 → 음성 (voice.seq가 바뀔 때 1번)
                                                       signal 블록 → 신호등 ESP32
```

화면과 음성은 **같은 메시지**를 받아 각자 바로 출력하므로 같은 판정을 같은 때 냅니다. PC에서 잰 차이는 0.1초 이내입니다(하트비트 한 번 이내). C와 연결이 끊기면 둘 다 1초 뒤 스스로 빨강 + "연결이 끊겼습니다"로 바뀝니다.

화면 파일(HTML·JS·CSS)은 [`web/screen/`](../../web/screen/)에 있고 판정 Pi(C)가 제공합니다. 화면을 고치면 C만 업데이트하면 됩니다.

## 설치 (Pi D, 한 번)

```bash
sudo apt install -y python3-pyqt5 python3-pyqt5.qtwebengine fonts-noto-cjk \
                    python3-numpy python3-yaml python3-serial alsa-utils
aplay assets/voice/idle.wav       # 스피커 확인 (안 들리면 sudo raspi-config > System Options > Audio)
```

## 실행

```bash
# Pi C: 판정 + 상태 서버 (config/hub_c.yaml의 state_server bind를 0.0.0.0:8080으로)
python -m psafe --config config/hub_c.yaml

# Pi D: 화면 + 음성 + 신호등 (명령 하나)
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080 --light-port /dev/ttyUSB0

# 판정 Pi 없이 화면만 시연 (키 1~6, 0 = 수신 중단). 음성은 나오지 않음
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --demo --windowed
```

| 옵션 | 뜻 |
|---|---|
| `--server` | 판정 Pi(C) 주소. 화면과 음성·신호등이 **같은 주소**를 씁니다 |
| `--voice command` | 음성 재생기. `command`=aplay(Pi, 기본), `winsound`(Windows PC), `log`(소리 없이 로그만) |
| `--voice-dir` | 음성 파일 폴더 (기본 `assets/voice`) |
| `--light-port` | 신호등 ESP32 시리얼 포트. 없으면 가짜 ESP32(로그) |
| `--no-output` | 화면만 띄움 (음성·신호등을 따로 실행할 때) |
| `--output-config` | 출력 프로그램 기본 설정 (기본 `config/output_d.yaml`, 위 옵션이 덮어씀) |
| `--windowed` · `--debug` · `--hide-cursor` | 일반 창 · 카메라별 상태 줄 · 커서 숨김 |

종료 ESC, 새로고침 Ctrl+R. 실행기를 끄면 음성·신호등 프로그램도 같이 꺼집니다(신호등은 ESP32 워치독으로 빨강).

## 음성이 화면보다 늦게 나오는 경우

판정 Pi(C)의 출력 FSM은 **더 위험한 쪽**(초록 → 노랑 → 빨강)으로 바뀔 때는 바로 말하고, **풀어지는 쪽**으로 바뀔 때는 마지막 음성에서 `voice_gap_s`(기본 3초)가 지난 뒤 말합니다. 사람 있음 ↔ 확인 중이 빠르게 오갈 때 음성이 겹치지 않게 하려는 설계입니다(UI_SCREEN §3.2). 모든 전환에서 화면과 음성을 똑같이 맞추려면 C의 `config/hub_c.yaml`에서 `voice_gap_s: 0`으로 바꿉니다(대신 빠르게 바뀔 때 앞 음성이 끊길 수 있음).

## 부팅 시 자동 실행

`start_kiosk.sh`의 `C_URL`(판정 Pi 주소)과 `LIGHT_PORT`(신호등 포트)를 바꾼 뒤:

```bash
chmod +x deploy/pi_d/start_kiosk.sh
mkdir -p ~/.config/autostart
cat > ~/.config/autostart/exitguard-screen.desktop << EOF
[Desktop Entry]
Type=Application
Name=ExitGuard Screen
Exec=$(pwd)/deploy/pi_d/start_kiosk.sh
X-GNOME-Autostart-enabled=true
EOF
```

로그: `recordings/kiosk.log`. 끄기: `pkill -f start_kiosk.sh; pkill -f app_kiosk.py` (출력 프로그램도 같이 꺼짐).
