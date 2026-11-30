# 판정 Pi(C) 자동 실행: 전원만 넣으면 상태 서버(:8080)가 뜬다

Pi D는 Pi C의 `http://192.168.20.42:8080`에 접속해 화면·음성·LED를 냅니다. Pi C에 아래를 한 번 설치하면 **전원을 넣는 즉시** 서버가 뜨고(systemd, 로그인 불필요), Pi D는 C가 뜨는 순간 따라옵니다. 어느 쪽을 먼저 켜도 됩니다.

| 파일 | 역할 |
|---|---|
| `install_autostart.sh` | systemd 서비스 `exitguard-c` 등록·시작 (`test` 시험 서버 / `hub` 실제 판정 / `remove` 해제) |
| `exitguard-c.service` | 서비스 틀. 설치 스크립트가 사용자·저장소 경로를 채워 `/etc/systemd/system/`에 넣음 |
| `pi_c.env` | 설치 때 생김(git 제외). 시험 서버 옵션 `PSAFE_C_ARGS` |

## 설치 (Pi C, 한 번)

```bash
cd ~/parking-occupant-detection && git pull
bash deploy/pi_c/install_autostart.sh          # 지금 단계: 시험 서버(fake_states)
```

마지막 줄에 `상태 서버 응답 OK`와 `IP 192.168.20.42 확인`이 나오면 끝입니다. `sudo reboot` 후에도 다시 뜨는지 Pi D에서 `curl -s http://192.168.20.42:8080/api/state | head -c 80`로 확인합니다.

**부팅 직후 동작 (기본):** STARTING(빨강 "시스템을 시작하는 중") → 3초 뒤 IDLE(초록 "대기 중입니다" + 음성 idle). `deploy/pi_c/pi_c.env`의 `PSAFE_C_ARGS`로 바꿉니다: `--start 1`(STARTING 유지) · `--start a`(4초마다 7종 자동 순환). 바꾼 뒤 `sudo systemctl restart exitguard-c`.

## 키보드 없이 상태 바꾸기

서비스로 뜬 시험 서버는 Pi C 키보드를 읽지 않습니다. 대신:

```bash
# 1) 어느 기기에서든 HTTP로 키 보내기 (1~7, 0 멈춤/재개, a 자동, s SOS)
curl -d 4 http://192.168.20.42:8080/api/test/key

# 2) Pi D에 USB 키보드를 꽂고 숫자 키 (Pi D 기본 설정 --testkeys가 C로 보냄)

# 3) 예전처럼 Pi C 키보드로 하려면 서비스를 잠시 멈추고 손으로 실행
sudo systemctl stop exitguard-c
PYTHONPATH=src python3 -m psafe.tools.fake_states --bind 0.0.0.0:8080
sudo systemctl start exitguard-c                 # 끝나면 다시
```

`q`(종료)를 보내면 서버가 SHUTDOWN을 보내고 꺼졌다가 2초 뒤 systemd가 다시 띄웁니다.

## 관리

```bash
systemctl status exitguard-c                     # 상태
journalctl -u exitguard-c -f                     # 실시간 로그 ([C 송신] 줄)
sudo systemctl restart exitguard-c               # 다시 시작
bash deploy/pi_c/install_autostart.sh remove     # 자동 실행 해제
```

## IP를 192.168.20.42로 고정

Pi D 기본 주소가 `192.168.20.42`이므로 C의 IP가 바뀌면 안 됩니다. 이미 고정했다면 넘어갑니다. 공유기에서 DHCP 예약을 하거나, Pi C에서 지금 연결(Wi-Fi)에 고정 IP를 줍니다:

```bash
CON="$(nmcli -t -f NAME connection show --active | head -1)"   # 지금 쓰는 연결 이름
GW="$(ip route | awk '/^default/{print $3; exit}')"              # 지금 게이트웨이
echo "$CON / $GW"
sudo nmcli connection modify "$CON" ipv4.method manual \
     ipv4.addresses 192.168.20.42/24 ipv4.gateway "$GW" ipv4.dns "$GW"
sudo nmcli connection up "$CON"
hostname -I                                                       # 192.168.20.42 확인
```

다른 망(핫스팟 등)으로 옮기면 그 망의 주소로 Pi D의 `deploy/pi_d/kiosk.env`를 바꿉니다(`bash deploy/pi_d/install_autostart.sh http://<새 주소>:8080`).

## 실제 판정으로 바꿀 때

카메라 노드가 준비되면 `config/hub_c.yaml`의 `state_server` `bind`를 `0.0.0.0:8080`으로 바꾸고:

```bash
bash deploy/pi_c/install_autostart.sh hub
```

Pi D는 그대로 둡니다(같은 주소·같은 메시지 규격). 운용 때는 Pi D `kiosk.env`의 `PSAFE_KIOSK_ARGS=`를 비워 시험 키 전달을 끕니다.
