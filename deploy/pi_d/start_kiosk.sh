#!/bin/bash
# 출력 Pi(D) 부팅 시 자동 실행: 이용자 안내 화면 + 음성(스피커) + 신호등을 한 번에.
#   app_kiosk.py가 화면을 띄우고, 음성·신호등 출력 프로그램을 자식 프로세스로 함께 띄운다.
#   등록: deploy/pi_d/README.md 참고 (~/.config/autostart/exitguard-screen.desktop)
#   판정 Pi(C) 주소는 아래 C_URL 또는 환경 변수 PSAFE_SCREEN_URL로 바꾼다.

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
C_URL="${PSAFE_SCREEN_URL:-http://192.168.20.100:8080}"   # 판정 Pi(C) 주소로 바꿀 것
LIGHT_PORT="${PSAFE_LIGHT_PORT:-}"                         # 신호등 ESP32 포트 (예: /dev/ttyUSB0). 비우면 가짜 ESP32
LOG="$REPO/recordings/kiosk.log"
mkdir -p "$REPO/recordings"
cd "$REPO" || exit 1

export DISPLAY="${DISPLAY:-:0}"
export QT_QPA_PLATFORM=xcb

ARGS=(--server "$C_URL" --hide-cursor --voice command)
[ -n "$LIGHT_PORT" ] && ARGS+=(--light-port "$LIGHT_PORT")

# 화면 + 음성 + 신호등. 비정상 종료 시 3초 뒤 다시 시작, ESC로 정상 종료하면 멈춘다.
while true; do
  echo "[$(date)] screen start ($C_URL)" >> "$LOG"
  /usr/bin/python3 "$REPO/deploy/pi_d/app_kiosk.py" "${ARGS[@]}" >> "$LOG" 2>&1
  [ $? -eq 0 ] && break
  sleep 3
done
