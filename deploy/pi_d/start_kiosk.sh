#!/bin/bash
# 출력 Pi(D) 부팅 시 자동 실행: 이용자 안내 화면 + 출력 프로그램(음성·신호등).
#   등록: deploy/pi_d/README.md 참고 (~/.config/autostart/exitguard-screen.desktop)
#   판정 Pi(C) 주소는 아래 C_URL 또는 환경 변수 PSAFE_SCREEN_URL로 바꾼다.

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
C_URL="${PSAFE_SCREEN_URL:-http://192.168.20.100:8080}"
LOG="$REPO/recordings/kiosk.log"
mkdir -p "$REPO/recordings"
cd "$REPO" || exit 1

export DISPLAY="${DISPLAY:-:0}"
export QT_QPA_PLATFORM=xcb

# 출력 프로그램(음성·신호등)도 같이 띄울 때 주석 해제. config/output_d.yaml의 server를 C 주소로 바꿔 둘 것.
# ( while true; do python3 -m psafe --config config/output_d.yaml >> "$LOG" 2>&1; sleep 3; done ) &

# 화면. 비정상 종료 시 3초 뒤 다시 시작, ESC로 정상 종료하면 멈춘다.
while true; do
  echo "[$(date)] screen start ($C_URL)" >> "$LOG"
  /usr/bin/python3 "$REPO/deploy/pi_d/app_kiosk.py" --server "$C_URL" --hide-cursor >> "$LOG" 2>&1
  [ $? -eq 0 ] && break
  sleep 3
done
