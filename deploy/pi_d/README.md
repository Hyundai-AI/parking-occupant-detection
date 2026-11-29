# 출력 Pi(D) 화면 실행

출력 Pi(D)의 터치스크린에 이용자 안내 화면을 띄우는 파일입니다. 규격은 [docs/UI_SCREEN.md](../../docs/UI_SCREEN.md)를 따릅니다.

| 파일 | 역할 |
|---|---|
| `app_kiosk.py` | 판정 Pi(C)의 화면(`http://<C>:8080/`)을 전체화면으로 띄우는 실행기 (PyQt5). C에 연결할 수 없으면 빨간 화면 + 2초마다 재시도 |
| `start_kiosk.sh` | 부팅 시 자동 실행 스크립트 (비정상 종료 시 재시작) |

화면 자체(HTML·JS·CSS)는 [`web/screen/`](../../web/screen/)에 있고, 판정 Pi(C)의 상태 서버가 제공합니다. 화면을 고치면 C만 업데이트하면 됩니다.

## 설치 (Pi D)

```bash
sudo apt install -y python3-pyqt5 python3-pyqt5.qtwebengine fonts-noto-cjk
```

## 실행

```bash
# Pi C: 판정 + 상태 서버 (config/hub_c.yaml의 state_server bind를 0.0.0.0:8080으로)
python -m psafe --config config/hub_c.yaml

# Pi D: 화면
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --server http://<C 주소>:8080

# 판정 Pi 없이 화면만 시연 (키 1~6: 시작·대기·확인 중·사람 있음·판단 불가·RGB 끊김, 0: 수신 중단)
DISPLAY=:0 python3 deploy/pi_d/app_kiosk.py --demo --windowed
```

옵션: `--windowed`(일반 창), `--debug`(카메라별 상태 줄), `--hide-cursor`. 종료 ESC, 새로고침 Ctrl+R.

Chromium을 쓸 수 있으면 실행기 대신 `chromium --kiosk --noerrdialogs --disable-infobars http://<C 주소>:8080/`도 됩니다. 이 경우 C가 꺼져 있을 때 오류 페이지가 남으므로, 실행기 쪽이 더 안전합니다.

## 안내 음성 (스피커)

음성은 화면이 아니라 출력 프로그램이 재생합니다. 음성 파일(`assets/voice/*.wav`)은 PC에서 `python -m psafe.tools.make_voice`로 만들어 커밋하거나 Pi D에 복사합니다.

```bash
aplay assets/voice/idle.wav                 # 스피커 확인 (안 들리면 sudo raspi-config > System Options > Audio)
# config/output_d.yaml: server를 C 주소로, voice를 { player: command, options: { directory: assets/voice } }로
python -m psafe --config config/output_d.yaml
```

## 부팅 시 자동 실행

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

`start_kiosk.sh`의 `C_URL`을 판정 Pi(C) 주소로 바꿉니다. 로그: `recordings/kiosk.log`. 끄기: `pkill -f start_kiosk.sh; pkill -f app_kiosk.py`.
