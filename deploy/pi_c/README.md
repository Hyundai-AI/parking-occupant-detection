# 판정 Pi(C) 자동 실행: 전원만 넣으면 판정 + 상태 서버(:8080)가 뜬다

Pi C(192.168.20.42)는 카메라 노드 A·B·RGB의 보고를 UDP 5005로 받아 판정하고, 결과를 HTTP 8080으로 내보냅니다. Pi D는 `http://192.168.20.42:8080`에 접속해 화면·음성·LED를 냅니다. 아래를 한 번 설치하면 **전원을 넣는 즉시** 뜹니다(systemd, 로그인 불필요). 어느 Pi를 먼저 켜도 됩니다.

```
 Pi A ─┐ UDP 5006↔5005
 Pi B ─┼──────────────▶ Pi C 192.168.20.42  판정(A·B + RGB 차량 검사 사이클) ──HTTP 8080──▶ Pi D 화면·LED·음성
 Pi RGB┘                 config/field/hub_c.local.yaml
```

| 파일 | 역할 |
|---|---|
| `install_autostart.sh` | systemd 서비스 `exitguard-c` 등록·시작. `hub` 실제 판정 / `test` 시험 서버 / `remove` 해제 |
| `exitguard-c.service` | 서비스 틀. 설치 스크립트가 사용자·저장소 경로·실행 명령을 채움 |
| `../../config/field/hub_c.yaml` | 실기 허브 설정 (bind 0.0.0.0, IP 계획대로 노드 주소) |
| `../../config/field/hub_c.local.yaml` | 설치 때 위 파일을 복사해 생김 (git 제외, 현장에서 바뀐 IP 반영). 서비스가 이 파일로 실행 |
| `../../config/field/node_*_dummy.yaml` | 카메라 없이 실제 네트워크를 시험하는 가짜 노드 (C 192.168.20.42로 보고) |

## 1. 실제 판정 설치 (Pi C)

IP 계획 (docs/HW_BRINGUP.md §1-5):

| Pi | IP | 포트 |
|---|---|---|
| A | 192.168.20.22 | UDP 5006 |
| B | 192.168.20.10 | UDP 5007 |
| RGB | 192.168.20.30 | UDP 5008 |
| C | 192.168.20.42 | UDP 5005 · HTTP 8080 |
| D | 192.168.20.23 | — |

```bash
cd ~/parking-occupant-detection && git pull
bash deploy/pi_c/install_autostart.sh hub
```

현장(핫스팟 등)에서 노드 IP가 바뀌면 바뀐 것만: `bash deploy/pi_c/install_autostart.sh hub B=192.168.20.11`. 계획대로 되돌리기: `RESET=1 bash deploy/pi_c/install_autostart.sh hub`.

**노드가 아직 없을 때:** Pi D는 빨강 "확인할 수 없습니다"(판단 불가, `A_timeout`)를 냅니다. 고장이 아니라 **노드 무응답 = 막는 쪽**이라는 정상 동작입니다. 노드가 뜨는 순간 확인 중(노랑) → 대기(초록)로 바뀝니다.

**카메라 노드 쪽에 맞출 것** (각 노드 설정의 `link` 절):

```yaml
link:
  hub: 192.168.20.42:5005      # Pi C
  bind: 0.0.0.0:5006           # A=5006, B=5007, RGB=5008 (127.0.0.1이면 C의 제어를 못 받음)
```

## 2. 카메라 없이 실제 네트워크 시험 (리허설)

가짜 카메라 노드를 띄워 **노드 → (Wi-Fi UDP) → C 판정 → (HTTP) → D 출력** 실제 경로를 확인합니다.

```bash
# 카메라 Pi 각각에서 (A는 a, B는 b, RGB는 rgb)
cd ~/parking-occupant-detection && git pull
python3 -m psafe --config config/field/node_a_dummy.yaml
```

카메라 Pi가 준비되지 않았으면 **노트북 한 대**에서 셋 다 띄워도 됩니다(창 3개, `PYTHONPATH=src`, 저장소에 `pip install -e ".[node]"` 상태). 그때 C 설치는 셋 다 노트북 IP로: `hub A=<노트북 IP> B=<노트북 IP> RGB=<노트북 IP>` (끝나면 `RESET=1 ... hub`).

가짜 노드 A는 60초 주기로 "비어 있음 15초 → 사람 5초 → 비어 있음"을 반복합니다. Pi D에서 보이는 순서:

| 때 | 화면 · LED | 음성 |
|---|---|---|
| 노드 뜨기 전 | 빨강 "확인할 수 없습니다" | unknown |
| 노드 뜬 직후 | 노랑 "확인 중입니다" → 약 4초 뒤 초록 "대기 중입니다" | checking |
| 15초 | 노랑 "차량 안에 사람이 있습니다" | occupied |
| 20초 | 노랑 "확인 중입니다" → 약 4초 뒤 "하차 인원 확인 중입니다" | checking |
| 약 39초 | 빨강 "하차 인원이 맞지 않습니다" | unknown |

마지막 빨강은 **정상**입니다: 사이클 판정은 RGB 카메라가 센 하차 인원이 실내 최대 인원 이상이어야 완료(CONFIRMED)하는데, 가짜 RGB 노드는 사람을 세지 못해 15초(`stuck_timeout_s`) 뒤 불일치로 막습니다. 실제 RGB 카메라를 붙이면 "확인이 끝났습니다"(초록)로 끝납니다. 시간은 PC에서 같은 구성(루프백 UDP)으로 측정한 값입니다.

## 3. 확인 · 관리

```bash
journalctl -u exitguard-c -f          # 판정 로그: [UNKNOWN] / [CHECKING] / [EMPTY] 바뀔 때마다 한 줄
                                      # 5초마다 status: rx {'ok': ...} 가 늘면 노드 보고가 들어오는 중
systemctl status exitguard-c
sudo systemctl restart exitguard-c
bash deploy/pi_c/install_autostart.sh remove     # 자동 실행 해제
```

| 증상 | 확인 |
|---|---|
| Pi D 계속 빨강, 로그에 `A: 무응답` | 노드가 C IP·5005로 보내는지(노드 `link.hub`), Pi C에서 `ping <노드 IP>` |
| 로그 rejected `no_echo`가 계속 늘어남 | C의 노드 IP가 틀림 → `install_autostart.sh hub A=… B=… RGB=…` 다시 |
| 설치 때 "8080을 다른 프로그램이 쓰고 있습니다" | 손으로 띄운 `fake_states`·`psafe` 창을 `q`/Ctrl+C로 끄고 다시 |
| Pi D "연결이 끊겼습니다" | Pi C 서비스 상태, Pi D에서 `curl -s http://192.168.20.42:8080/api/state` |

서비스를 끄면(`systemctl stop`, 종료 신호 SIGINT) C가 SHUTDOWN 판정을 한 번 보내므로 Pi D는 빨강 "시스템이 멈췄습니다"로 끝납니다.

## 4. 시험 서버로 되돌리기 (출력만 확인)

판정 없이 출력 상태를 골라 보내는 시험 서버로 바꿀 수 있습니다.

```bash
bash deploy/pi_c/install_autostart.sh test
curl -d 4 http://192.168.20.42:8080/api/test/key     # 1~8 상태, 0 멈춤/재개, a 자동 (Pi D 키보드도 가능)
```

옵션은 `deploy/pi_c/pi_c.env`(`--start 8` 부팅 3초 뒤 IDLE, `--start a` 자동 순환). 실제 판정으로 돌아갈 때는 `bash deploy/pi_c/install_autostart.sh hub`.

## IP를 192.168.20.42로 고정

Pi D 기본 주소가 `192.168.20.42`이므로 C의 IP가 바뀌면 안 됩니다. 이미 고정했다면 넘어갑니다.

```bash
CON="$(nmcli -t -f NAME connection show --active | head -1)"   # 지금 쓰는 연결 이름
GW="$(ip route | awk '/^default/{print $3; exit}')"              # 지금 게이트웨이
echo "$CON / $GW"
sudo nmcli connection modify "$CON" ipv4.method manual \
     ipv4.addresses 192.168.20.42/24 ipv4.gateway "$GW" ipv4.dns "$GW"
sudo nmcli connection up "$CON"
hostname -I
```

다른 망(핫스팟 등)으로 옮기면 그 망의 주소로 Pi D의 `deploy/pi_d/kiosk.env`를, 노드 IP가 바뀌면 위 1번 명령을 다시 실행합니다(docs/COMM_PROTOCOL.md §4.2).
