# 조명 Pi (E, rpi-lhs5979): 적외선 조명 릴레이

C가 검사(ANALYZING) 직전에 HTTP로 켬을 보내면 GPIO26으로 릴레이를 켜고 "켜졌다"고 답한다. C는 그 답을 받고 0.5초 뒤 분석을 시작하고, 결과가 나오면 끔을 보낸다. 10초 안에 답이 없으면 C는 분석하지 않고 대기 화면에 "적외선 조명이 켜지지 않아 시스템 점검이 필요합니다!" 배너를 띄운다.

- 코드: `src/psafe/light/server.py` (C 쪽 `src/psafe/hub/light.py`, 규격 `docs/COMM_PROTOCOL.md` §9.6)
- 예전 RGB 카메라 Pi(rpi-lhs5979)를 다시 쓴다. ESP32(`deploy/esp32_ir_light/`)와 같은 규격이라 C는 주소만 바꾸면 된다.

## 배선

| 릴레이 모듈 | Pi 4 핀 (물리 번호) |
|---|---|
| VCC | 5V (2번) |
| GND | GND (6번) |
| IN | GPIO26 (37번) |

| 릴레이 출력 | 연결 |
|---|---|
| COM | 조명 전원(건전지·어댑터) (+) |
| NO | 조명 (+) |
| NC | 연결 안 함 |
| (릴레이 밖) | 조명 (−) → 조명 전원 (−) |

NO를 써서 Pi가 꺼지거나 프로그램이 멈추면 조명이 꺼지게 한다. Pi GPIO는 3.3 V라 LOW에서 켜지는 5V 릴레이 모듈은 완전히 꺼지지 않을 수 있다. H/L 점퍼가 있으면 H로 두고, 모듈이 LOW에서 켜지면 실행할 때 `--active-low`를 준다.

## 준비 (처음 한 번)

```
sudo apt install -y python3-gpiozero python3-lgpio     # 보통 이미 깔려 있음
cd ~ && ls -d */ | grep -i parking                     # 저장소 위치 확인. 없으면 아래로 받기
git clone https://github.com/Hyundai-AI/parking-occupant-detection.git
cd ~/parking-occupant-detection && git pull
deploy/setup_venv.sh e                                 # 가상환경 ~/psafe-venv 준비
deploy/run.sh e --install && source ~/.bashrc           # 별칭 psafe 등록
hostname -I                                            # 이 Pi의 IP (C 설정에 넣음. 현장 rpi-lhs5979 = 192.168.20.30)
```

## 실행

```
psafe                                   # = deploy/run.sh e (코드 받기 → 조명 서버 실행, Ctrl+C로 종료 시 조명 끔)
PSAFE_LIGHT_ARGS="--active-low" psafe   # 릴레이가 LOW에서 켜질 때
PSAFE_LIGHT_ARGS="--pin 17" psafe       # 다른 핀을 쓸 때 (BCM 번호)
```

시작 로그: `IR light server on http://0.0.0.0:8090 (GPIO26 active-high, gpiozero, auto-off 30s)`.
C가 켬·끔을 보낼 때마다 `[light] ON (from 192.168.20.42)` / `[light] OFF (...)`가 찍힌다.

## 자동 실행 (시연·현장)

`psafe`를 터미널에서 직접 돌리면 SSH 창을 닫거나 Ctrl+C(선택 없이 누른 복사 단축키 포함)에 꺼진다. 꺼져 있으면 C는 10초 뒤 점검 배너를 띄운다. 현장에서는 서비스로 돌린다:

```
pkill -f "python.* -m psafe\.light"
# 현장 주소일 때만 자동 실행하려면 이 대신 deploy/autostart/install.sh e 192.168.20.30 (psafe-light를 끄고 psafe-auto로 바꾼다, deploy/autostart/README.md)
sudo cp deploy/pi_light/psafe-light.service /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now psafe-light
systemctl status psafe-light --no-pager      # active (running)
journalctl -u psafe-light -f                 # [light] ON / OFF (여기서 Ctrl+C는 로그 보기만 멈춤)
```

- 재부팅해도 자동으로 켜지고, 죽으면 2초 뒤 다시 뜬다. 서비스로 돌리는 동안에는 `psafe`를 직접 실행하지 않는다.
- 코드를 새로 받으면: `git pull && sudo systemctl restart psafe-light`
- 끄기: `sudo systemctl stop psafe-light` (자동 실행까지 없애기: `sudo systemctl disable --now psafe-light`)

## 시험 (C에서)

```
curl -sS -m 3 -X POST -H 'Content-Type: application/json' -d '{"on":true}'  http://<E IP>:8090/light
curl -sS -m 3 -X POST -H 'Content-Type: application/json' -d '{"on":false}' http://<E IP>:8090/light
```

릴레이가 딸깍하고 조명이 켜졌다 꺼지면 된다. 반대로 동작하면 `--active-low`.

## C에 연결

C의 `config/field/hub_c.yaml`:

```yaml
  light:
    url: http://<E IP>:8090
```

C 시작 로그에 `IR light: device http://<E IP>:8090 (confirm timeout 10.0s)`, 분석할 때 `IR light on confirmed by device`가 나오면 연결된 것이다.

## 문제 해결

| 증상 | 확인 |
|---|---|
| `[run] 필요한 패키지가 있는 파이썬을 찾지 못했습니다 (import gpiozero)` | `sudo apt install -y python3-gpiozero python3-lgpio` |
| `GPIO busy` / `lgpio.error` | 다른 프로그램이 GPIO26을 쓰는 중. `pkill -f "m psafe.light"` 뒤 다시 실행, 그래도 안 되면 재부팅 |
| C에서 `curl`이 안 됨 | E에서 `hostname -I`로 IP 확인, 서버가 켜져 있는지 확인. 재부팅 뒤 IP가 바뀌면 C의 `url`도 바꾼다 |
| 대기 화면에 점검 배너 | C가 10초 동안 E의 답을 못 받음. E 서버·전원·Wi-Fi 확인. E가 다시 응답하면 다음 터치부터 정상 |
