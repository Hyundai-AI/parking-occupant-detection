#!/bin/bash
# 판정 Pi(C): 전원을 넣으면 상태 서버(:8080)가 자동으로 뜨게 등록한다.
#   bash deploy/pi_c/install_autostart.sh hub                    # 실제 판정 (IP는 config/field/hub_c.yaml 계획대로)
#   bash deploy/pi_c/install_autostart.sh hub B=192.168.20.11    # 현장에서 바뀐 노드 IP만 바꿈
#   RESET=1 bash deploy/pi_c/install_autostart.sh hub            # 바꾼 IP를 버리고 계획대로
#   bash deploy/pi_c/install_autostart.sh test                         # 시험 서버(fake_states)
#   bash deploy/pi_c/install_autostart.sh remove                       # 자동 실행 해제
set -e
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
MODE="${1:-test}"; shift || true
UNIT=exitguard-c.service
EXPECT_IP="192.168.20.42"
TEMPLATE="$REPO/config/field/hub_c.yaml"
LOCAL="$REPO/config/field/hub_c.local.yaml"       # IP를 채운 실기 설정 (git 제외)

if [ "$MODE" = "remove" ]; then
  sudo systemctl disable --now "$UNIT" || true
  sudo rm -f "/etc/systemd/system/$UNIT"
  sudo systemctl daemon-reload
  echo "자동 실행 해제됨"; exit 0
fi

is_ip() { [[ "$1" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]]; }

case "$MODE" in
  test)
    EXEC='/usr/bin/python3 -m psafe.tools.fake_states --bind 0.0.0.0:8080 --headless $PSAFE_C_ARGS' ;;
  hub)
    # 커밋된 IP 계획(config/field/hub_c.yaml)이 기본. 인자로 준 노드만 바꾼다. 인자 없이 다시 실행하면 지난번 값 유지
    { [ ! -f "$LOCAL" ] || [ "${RESET:-}" = 1 ]; } && cp "$TEMPLATE" "$LOCAL"
    for kv in "$@"; do
      name="${kv%%=*}"; ip="${kv#*=}"
      case "$name" in A) port=5006 ;; B) port=5007 ;; RGB) port=5008 ;;
        *) echo "알 수 없는 인자: $kv  (A=<IP> B=<IP> RGB=<IP>)"; exit 1 ;; esac
      is_ip "$ip" || { echo "$name IP 형식이 틀림: '$ip'  (예: A=192.168.20.22)"; exit 1; }
      sed -i -E "s|(name: $name, address: \")[^\"]*(\")|\1$ip:$port\2|" "$LOCAL"
    done
    echo "실기 설정: $LOCAL"
    grep -n "address:" "$LOCAL" | sed 's/^/  /'
    # 설정이 읽히는지 미리 확인 (틀리면 서비스가 2초마다 재시작만 반복하므로)
    (cd "$REPO" && PYTHONPATH=src python3 -c "
from psafe.common.config import read_yaml, parse_hub_config
parse_hub_config(read_yaml('config/field/hub_c.local.yaml'))") || { echo "설정 오류: $LOCAL"; exit 1; }
    EXEC='/usr/bin/python3 -m psafe --config config/field/hub_c.local.yaml' ;;
  *) echo "사용법: $0 [hub [A=<IP>] [B=<IP>] [RGB=<IP>] | test | remove]"; exit 1 ;;
esac

# 의존 패키지 (시스템 python3에 설치)
python3 -c "import numpy, yaml" 2>/dev/null || sudo apt install -y python3-numpy python3-yaml

# pi_c.env: 시험 서버 옵션. 기본은 부팅 3초 뒤 IDLE(초록 대기)로 넘어감
if [ ! -f "$REPO/deploy/pi_c/pi_c.env" ]; then
  cat > "$REPO/deploy/pi_c/pi_c.env" <<ENV
# 시험 서버(test 모드) 옵션 (바꾼 뒤: sudo systemctl restart $UNIT)
#   --start 8  부팅 3초 뒤 IDLE   --start 1  STARTING 그대로   --start a  4초마다 자동 순환
PSAFE_C_ARGS=--start 8
ENV
fi

# 8080을 쥐고 있는 손 실행 서버가 있으면 서비스가 뜨지 못한다
if curl -s -m 1 -o /dev/null http://127.0.0.1:8080/api/state && ! systemctl is-active --quiet "$UNIT"; then
  echo "주의: 8080을 다른 프로그램이 쓰고 있습니다 (손으로 띄운 fake_states/psafe?). 그 창에서 q 또는 Ctrl+C 후 다시 실행하세요."
  pgrep -af "fake_states|psafe" | grep -v install_autostart || true
  exit 1
fi

sed -e "s|@USER@|$(id -un)|g" -e "s|@REPO@|$REPO|g" -e "s|@EXEC@|$EXEC|g" \
    "$REPO/deploy/pi_c/exitguard-c.service" | sudo tee "/etc/systemd/system/$UNIT" > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable "$UNIT"
sudo systemctl restart "$UNIT"
sleep 3

echo "----------------------------------------------------------------"
echo "모드: $MODE"
systemctl --no-pager --lines=0 status "$UNIT" | head -3 || true
if S="$(curl -sf -m 2 http://127.0.0.1:8080/api/state)"; then echo "${S:0:80}"; echo "상태 서버 응답 OK"; else echo "상태 서버 응답 없음: journalctl -u $UNIT -n 30"; fi
IPS="$(hostname -I)"
echo "이 Pi의 IP: $IPS"
case " $IPS " in
  *" $EXPECT_IP "*) echo "IP $EXPECT_IP 확인 - Pi D 기본 주소와 일치" ;;
  *) echo "주의: IP가 $EXPECT_IP 가 아닙니다. 고정 IP를 설정하거나(deploy/pi_c/README.md) Pi D의 kiosk.env 주소를 바꾸세요." ;;
esac
[ "$MODE" = hub ] && echo "판정 로그: journalctl -u $UNIT -f   (노드가 없으면 UNKNOWN '무응답'이 정상)"
exit 0
