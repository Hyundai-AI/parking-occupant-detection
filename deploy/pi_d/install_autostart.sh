#!/bin/bash
# 출력 Pi(D): 전원을 넣으면 데스크톱 자동 로그인 -> 화면 + 음성 + LED가 자동으로 뜨게 등록한다.
#   bash deploy/pi_d/install_autostart.sh                          # C 주소 기본 192.168.20.42
#   bash deploy/pi_d/install_autostart.sh http://192.168.20.42:8080
#   bash deploy/pi_d/install_autostart.sh remove
set -e
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
AUTOSTART="$HOME/.config/autostart"
DESKTOP="$AUTOSTART/exitguard-screen.desktop"

if [ "${1:-}" = "remove" ]; then
  rm -f "$DESKTOP"; echo "자동 실행 해제됨 (재부팅 후 적용)"; exit 0
fi
C_URL="${1:-http://192.168.20.42:8080}"

chmod +x "$REPO/deploy/pi_d/start_kiosk.sh"

# kiosk.env: 판정 Pi 주소와 옵션 (git에 올라가지 않음)
if [ ! -f "$REPO/deploy/pi_d/kiosk.env" ] || [ -n "${1:-}" ]; then
  cat > "$REPO/deploy/pi_d/kiosk.env" <<ENV
# Pi D 자동 실행 설정 (바꾼 뒤 재부팅, 또는 pkill -f app_kiosk.py 하면 3초 뒤 새 설정으로 다시 뜸)
PSAFE_SCREEN_URL=$C_URL
PSAFE_LED_PINS=17,27,22
# 시험 기간: --timing(전환 시각 로그) --testkeys(Pi D 키보드 숫자 -> C 시험 서버). 운용 때는 빈 값으로: PSAFE_KIOSK_ARGS=
PSAFE_KIOSK_ARGS="--timing --testkeys"
ENV
fi

# 예전 자동 실행 항목(app_kiosk를 띄우던 것)은 겹치지 않게 치워 둔다
mkdir -p "$AUTOSTART"
for f in "$AUTOSTART"/*.desktop; do
  [ -e "$f" ] && [ "$f" != "$DESKTOP" ] && grep -q "app_kiosk\|start_kiosk" "$f" && \
    { mv "$f" "$f.disabled"; echo "예전 항목 끔: $f -> $f.disabled"; }
done
cat > "$DESKTOP" <<DESK
[Desktop Entry]
Type=Application
Name=ExitGuard Screen
Exec=$REPO/deploy/pi_d/start_kiosk.sh
X-GNOME-Autostart-enabled=true
DESK
echo "등록: $DESKTOP"

# 키오스크에 필요한 시스템 설정: 데스크톱 자동 로그인, 화면 꺼짐 끔
if command -v raspi-config > /dev/null; then
  sudo raspi-config nonint do_boot_behaviour B4 && echo "데스크톱 자동 로그인: 켬"
  sudo raspi-config nonint do_blanking 1 && echo "화면 보호기(꺼짐): 끔"
fi
# 지금 맞춰 둔 스피커 볼륨을 재부팅 뒤에도 유지
sudo alsactl store 2>/dev/null && echo "스피커 볼륨 저장" || true

echo "----------------------------------------------------------------"
echo "C 주소: $C_URL"
if S="$(curl -sf -m 2 "$C_URL/api/state")"; then echo "${S:0:80}"; echo "C 상태 서버 응답 OK"; else echo "C 응답 없음 (C가 꺼져 있어도 됨: D는 빨간 화면으로 기다리다 C가 뜨면 바로 따라옴)"; fi
echo "확인: sudo reboot  ->  로그 tail -f $REPO/recordings/kiosk.log"
