#!/bin/bash
# 판정 Pi(C): 전원을 넣으면 상태 서버(:8080)가 자동으로 뜨게 등록한다.
#   bash deploy/pi_c/install_autostart.sh          # 시험 서버(fake_states) - 지금 단계
#   bash deploy/pi_c/install_autostart.sh hub      # 실제 판정(python -m psafe --config config/hub_c.yaml)
#   bash deploy/pi_c/install_autostart.sh remove   # 자동 실행 해제
set -e
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
MODE="${1:-test}"
UNIT=exitguard-c.service
EXPECT_IP="192.168.20.42"

if [ "$MODE" = "remove" ]; then
  sudo systemctl disable --now "$UNIT" || true
  sudo rm -f "/etc/systemd/system/$UNIT"
  sudo systemctl daemon-reload
  echo "자동 실행 해제됨"; exit 0
fi

case "$MODE" in
  test) EXEC='/usr/bin/python3 -m psafe.tools.fake_states --bind 0.0.0.0:8080 --headless $PSAFE_C_ARGS' ;;
  hub)  EXEC='/usr/bin/python3 -m psafe --config config/hub_c.yaml'
        grep -q "0.0.0.0:8080" "$REPO/config/hub_c.yaml" || \
          echo "주의: config/hub_c.yaml의 state_server bind를 0.0.0.0:8080으로 바꿔야 Pi D가 접속할 수 있습니다." ;;
  *) echo "사용법: $0 [test|hub|remove]"; exit 1 ;;
esac

# 의존 패키지 (시스템 python3에 설치)
python3 -c "import numpy, yaml" 2>/dev/null || sudo apt install -y python3-numpy python3-yaml

# pi_c.env: 시험 서버 옵션. 기본은 부팅 3초 뒤 IDLE(초록)로 넘어감
if [ ! -f "$REPO/deploy/pi_c/pi_c.env" ]; then
  cat > "$REPO/deploy/pi_c/pi_c.env" <<ENV
# 시험 서버 옵션 (바꾼 뒤: sudo systemctl restart $UNIT)
#   --start 2  부팅 3초 뒤 IDLE   --start 1  STARTING 그대로   --start a  4초마다 7종 자동 순환
PSAFE_C_ARGS=--start 2
ENV
fi

sed -e "s|@USER@|$(id -un)|g" -e "s|@REPO@|$REPO|g" -e "s|@EXEC@|$EXEC|g" \
    "$REPO/deploy/pi_c/exitguard-c.service" | sudo tee "/etc/systemd/system/$UNIT" > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable "$UNIT"
sudo systemctl restart "$UNIT"
sleep 2

echo "----------------------------------------------------------------"
systemctl --no-pager --lines=0 status "$UNIT" | head -3 || true
if S="$(curl -sf -m 2 http://127.0.0.1:8080/api/state)"; then echo "${S:0:80}"; echo "상태 서버 응답 OK"; else echo "상태 서버 응답 없음: journalctl -u $UNIT -n 30"; fi
IPS="$(hostname -I)"
echo "이 Pi의 IP: $IPS"
case " $IPS " in
  *" $EXPECT_IP "*) echo "IP $EXPECT_IP 확인 - Pi D 기본 주소와 일치" ;;
  *) echo "주의: IP가 $EXPECT_IP 가 아닙니다. 고정 IP를 설정하거나(deploy/pi_c/README.md) Pi D의 kiosk.env 주소를 바꾸세요." ;;
esac
