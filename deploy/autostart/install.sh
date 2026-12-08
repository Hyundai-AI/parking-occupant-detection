#!/usr/bin/env bash
# 보드 자동 실행 등록 / 해제. 각 보드에서 한 번 실행한다 (평소 psafe를 실행하던 터미널에서).
#
#   deploy/autostart/install.sh <a|b|c|d|e> <현장 IP>     등록
#   deploy/autostart/install.sh --remove                  해제 (이 보드에 등록한 것 모두)
#
#   a·b·c·e  systemd 서비스 psafe-auto (부팅 때, 로그인 없이). 로그: journalctl -u psafe-auto -f
#            e는 예전 서비스 psafe-light를 끄고 이것으로 바꾼다 (둘이 같이 돌면 GPIO·포트가 겹친다)
#   d        데스크톱 자동 실행 ~/.config/autostart/psafe-kiosk.desktop (화면이 있어야 해서 로그인 뒤).
#            D는 데스크톱 자동 로그인이 켜져 있어야 한다. 로그: ~/.cache/psafe-autostart.log
#
#   지금 셸에 PSAFE_VENV가 있으면 서비스에도 넣는다 (가상환경을 자동으로 못 찾는 보드).
#   시험: PSAFE_AUTOSTART_DRYRUN=1 이면 아무것도 바꾸지 않고 만들 내용만 출력한다.
set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
GUARD="$REPO/deploy/autostart/run_if_home.sh"
UNIT=/etc/systemd/system/psafe-auto.service
DESKTOP="$HOME/.config/autostart/psafe-kiosk.desktop"
DRY="${PSAFE_AUTOSTART_DRYRUN:-0}"
USER_NAME="$(id -un)"

run() { if [ "$DRY" = 1 ]; then echo "+ $*"; else "$@"; fi; }

if [ "${1:-}" = --remove ]; then
  if [ -f "$UNIT" ]; then
    run sudo systemctl disable --now psafe-auto
    run sudo rm -f "$UNIT"
    run sudo systemctl daemon-reload
    echo "[autostart] psafe-auto 서비스를 지웠습니다"
  fi
  if [ -f "$DESKTOP" ]; then
    run rm -f "$DESKTOP"
    echo "[autostart] 화면 자동 실행($DESKTOP)을 지웠습니다"
  fi
  exit 0
fi

ROLE="${1:-}"
IP="${2:-}"
case "$ROLE" in a|b|c|d|e) ;; *) echo "사용: $0 <a|b|c|d|e> <현장 IP>   |   $0 --remove"; exit 2 ;; esac
[[ "$IP" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "[autostart] 현장 IP를 넣어 주세요 (예: $0 $ROLE 192.168.20.42)"; exit 2; }
chmod +x "$GUARD" "$REPO/deploy/run.sh" 2>/dev/null

if [[ " $(hostname -I 2>/dev/null) " != *" $IP "* ]]; then
  echo "[autostart] 참고: 지금 이 보드의 주소($(hostname -I 2>/dev/null | xargs))에 $IP 가 없습니다."
  echo "            등록은 하지만, 이 주소를 받기 전까지는 자동 실행되지 않습니다."
fi

if [ "$ROLE" = d ]; then
  CONTENT="[Desktop Entry]
Type=Application
Name=ExitGuard kiosk (Pi D)
Comment=현장 주소($IP)일 때만 화면·음성·신호등 자동 실행
Exec=$GUARD d $IP --log
X-GNOME-Autostart-enabled=true
NoDisplay=true"
  if [ "$DRY" = 1 ]; then echo "--- $DESKTOP"; echo "$CONTENT"; exit 0; fi
  mkdir -p "$(dirname "$DESKTOP")"
  printf '%s\n' "$CONTENT" > "$DESKTOP"
  echo "[autostart] 등록: $DESKTOP"
  echo "            데스크톱 자동 로그인이 켜져 있어야 합니다 (sudo raspi-config -> System Options -> Boot / Auto Login -> Desktop Autologin)"
  echo "            확인: sudo reboot 뒤 화면이 저절로 뜨는지, 기록은 ~/.cache/psafe-autostart.log"
  exit 0
fi

ENV_LINES="Environment=PSAFE_AUTOSTART=1"
[ -n "${PSAFE_VENV:-}" ] && ENV_LINES="$ENV_LINES
Environment=PSAFE_VENV=$PSAFE_VENV"
[ -n "${PSAFE_C_IP:-}" ] && ENV_LINES="$ENV_LINES
Environment=PSAFE_C_IP=$PSAFE_C_IP"
[ "$ROLE" = e ] && [ -n "${PSAFE_LIGHT_ARGS:-}" ] && ENV_LINES="$ENV_LINES
Environment=PSAFE_LIGHT_ARGS=$PSAFE_LIGHT_ARGS"

CONTENT="# deploy/autostart/install.sh $ROLE $IP 가 만든 파일. 고치려면 그 명령을 다시 실행한다.
# 현장 주소($IP)일 때만 실행하고, 다른 주소면 아무것도 하지 않고 끝난다 (deploy/autostart/run_if_home.sh).
[Unit]
Description=ExitGuard auto start (role $ROLE, only at $IP)
After=network-online.target
Wants=network-online.target

[Service]
User=$USER_NAME
WorkingDirectory=$REPO
$ENV_LINES
ExecStart=$GUARD $ROLE $IP
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target"

if [ "$DRY" = 1 ]; then echo "--- $UNIT"; echo "$CONTENT"; fi
if [ "$ROLE" = e ] && systemctl list-unit-files psafe-light.service 2>/dev/null | grep -q psafe-light; then
  run sudo systemctl disable --now psafe-light
  echo "[autostart] 예전 조명 서비스 psafe-light를 껐습니다 (psafe-auto가 대신 실행)"
fi
if [ "$DRY" = 1 ]; then exit 0; fi
printf '%s\n' "$CONTENT" | sudo tee "$UNIT" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable psafe-auto
echo "[autostart] 등록: psafe-auto (역할 $ROLE, 현장 주소 $IP)"
echo "            지금 바로 켜기: 직접 띄운 psafe를 끈 뒤 sudo systemctl start psafe-auto   (또는 sudo reboot)"
echo "            로그: journalctl -u psafe-auto -f      끄기: sudo systemctl stop psafe-auto"
