# 보드 자동 실행 (현장 주소일 때만)

전원만 넣으면 각 보드가 자기 프로그램을 띄운다. 단, 그 보드가 **현장 주소**를 받았을 때만이다.
핫스팟 등 다른 곳에서는 주소가 달라서 아무것도 실행하지 않는다 (`run_if_home.sh`가 부팅 뒤 최대 90초 주소를 확인).

| 보드 | 역할 | 현장 주소 | 등록 명령 (그 보드의 저장소 폴더에서) | 방식 |
|---|---|---|---|---|
| rpi-syw3480 | A 카메라 | 192.168.20.22 | `deploy/autostart/install.sh a 192.168.20.22` | systemd `psafe-auto` |
| rpi-lyb3550 | B 카메라 | 192.168.20.10 | `deploy/autostart/install.sh b 192.168.20.10` | systemd `psafe-auto` |
| rpi-oeh4409 | C 판정 | 192.168.20.42 | `deploy/autostart/install.sh c 192.168.20.42` | systemd `psafe-auto` |
| rpi-jws9934 | D 화면 | 192.168.20.221 | `deploy/autostart/install.sh d 192.168.20.221` | 데스크톱 자동 실행 (자동 로그인 필요) |
| rpi-lhs5979 | E 조명 | 192.168.20.30 | `deploy/autostart/install.sh e 192.168.20.30` | systemd `psafe-auto` (예전 `psafe-light`를 대신함) |

- 실행하는 것은 평소의 `deploy/run.sh <역할> --no-pull`과 같다. **코드는 받지 않는다**: 새 코드는 `git pull` 뒤 `sudo systemctl restart psafe-auto` (D는 재부팅 또는 `deploy/run.sh d`).
- 가상환경을 자동으로 못 찾는 보드(예: `PSAFE_VENV`를 쓰는 보드)는, 평소 `psafe`가 되는 터미널에서 등록하면 그 값이 서비스에 들어간다.
- 서비스가 돌고 있을 때 `psafe`를 또 치면 두 개가 겹치지 않게 막고 안내한다. 직접 실행하려면 먼저 `sudo systemctl stop psafe-auto`.
- 로그: `journalctl -u psafe-auto -f` (D는 `~/.cache/psafe-autostart.log`). 해제: `deploy/autostart/install.sh --remove`.
- 보드 주소는 공유기 예약이나 netplan으로 고정해 둔다 (주소가 바뀌면 자동 실행되지 않는다).
