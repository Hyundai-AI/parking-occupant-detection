#!/bin/bash
# 출력 Pi(D) 부팅 시 자동 실행: 화면(터치스크린) + 음성(USB 스피커) + 신호등 LED(GPIO)를 한 번에.
#   app_kiosk.py가 화면을 띄우고, 음성·LED 출력 프로그램을 자식 프로세스로 함께 띄운다.
#   등록: bash deploy/pi_d/install_autostart.sh  (~/.config/autostart/exitguard-screen.desktop)
#   판정 Pi(C) 주소·옵션은 deploy/pi_d/kiosk.env (없으면 아래 기본값)에서 바꾼다.
#
# C가 아직 안 켜졌어도 바로 띄운다: 실행기가 빨간 화면을 보이며 2초마다 다시 연결하고,
# C의 서버가 뜨는 순간 화면·음성·LED가 따라온다.
# ESC(종료 코드 0)로 끄면 멈추고, 그 밖의 종료(오류, pkill -f app_kiosk.py)는 3초 뒤 다시 띄운다.
# 다시 띄울 때마다 kiosk.env를 새로 읽으므로 설정을 바꾼 뒤 pkill -f app_kiosk.py 하면 적용된다.

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
LOG="$REPO/recordings/kiosk.log"
mkdir -p "$REPO/recordings"
cd "$REPO" || exit 1

# 두 번 실행 방지 (자동 실행 + 손으로 실행이 겹치면 GPIO·스피커를 다툼)
exec 9>"/tmp/exitguard-kiosk.lock"
flock -n 9 || { echo "[$(date)] 이미 실행 중 - 종료" >> "$LOG"; exit 0; }

export DISPLAY="${DISPLAY:-:0}"
export QT_QPA_PLATFORM=xcb

while true; do
  # 로그가 5 MB를 넘으면 한 세대만 남기고 새로 시작 (--timing은 전환마다 줄을 남김)
  [ -f "$LOG" ] && [ "$(stat -c %s "$LOG")" -gt 5000000 ] && mv -f "$LOG" "$LOG.1"

  unset PSAFE_SCREEN_URL PSAFE_LED_PINS PSAFE_KIOSK_ARGS
  [ -f "$REPO/deploy/pi_d/kiosk.env" ] && . "$REPO/deploy/pi_d/kiosk.env"
  C_URL="${PSAFE_SCREEN_URL:-http://192.168.20.42:8080}"    # 판정 Pi(C) 주소
  LED_PINS="${PSAFE_LED_PINS:-17,27,22}"                     # 신호등 LED BCM 핀: 빨강,노랑,초록
  EXTRA_ARGS="${PSAFE_KIOSK_ARGS---timing --testkeys}"       # 시험 기간 기본값. 운용 때는 kiosk.env에서 빈 값으로
  ARGS=(--server "$C_URL" --hide-cursor --voice command --light led --led-pins "$LED_PINS" $EXTRA_ARGS)

  echo "[$(date)] screen start ($C_URL $EXTRA_ARGS)" >> "$LOG"
  /usr/bin/python3 "$REPO/deploy/pi_d/app_kiosk.py" "${ARGS[@]}" >> "$LOG" 2>&1
  CODE=$?
  echo "[$(date)] screen exit $CODE" >> "$LOG"
  [ $CODE -eq 0 ] && break
  sleep 3
done
