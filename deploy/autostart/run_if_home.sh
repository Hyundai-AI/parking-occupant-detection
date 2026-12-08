#!/usr/bin/env bash
# 전원만 넣으면 자동 실행 — 단, 이 보드가 "현장 주소"를 받았을 때만.
#
#   사용: deploy/autostart/run_if_home.sh <a|b|c|d|e> <현장 IP> [--log]   (deploy/autostart/install.sh가 등록한다)
#         --log  출력을 ~/.cache/psafe-autostart.log에 덧붙인다 (데스크톱 자동 실행에는 journal이 없어서)
#
#   부팅 뒤 이 보드의 IP(hostname -I)에 <현장 IP>가 나타나기를 최대 PSAFE_AUTOSTART_WAIT_S초(기본 90) 기다린다.
#     * 나타나면    -> deploy/run.sh <역할> --no-pull 실행 (현장: 전원만 넣으면 동작)
#     * 끝내 없으면 -> 아무것도 실행하지 않고 끝낸다 (핫스팟 등 다른 장소: 자동 실행 안 함, exit 0)
#   비교는 주소 전체가 같을 때만 (192.168.20.10 과 192.168.20.101 은 다르다).
#   코드는 받지 않는다(--no-pull): 부팅 때 인터넷이 없어도 멈추지 않고, 갑자기 새 코드로 바뀌지 않게.
#   화면 Pi(d)는 데스크톱 자동 실행으로 돌므로 systemd 대신 여기서 다시 띄운다 (비정상 종료 시 3초 뒤, 정상 종료면 멈춤).
#
# 시험용 환경 변수: PSAFE_AUTOSTART_EXEC (run.sh 대신 실행할 것), PSAFE_AUTOSTART_WAIT_S
set -u

ROLE="${1:-}"
WANT="${2:-}"
case "$ROLE" in a|b|c|d|e) ;; *) echo "사용: $0 <a|b|c|d|e> <현장 IP> [--log]"; exit 2 ;; esac
if [ "${3:-}" = --log ]; then
  mkdir -p "$HOME/.cache"
  exec >>"$HOME/.cache/psafe-autostart.log" 2>&1
fi
[[ "$WANT" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "[autostart] 현장 IP 형식이 아닙니다: '$WANT'"; exit 2; }

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
RUN="${PSAFE_AUTOSTART_EXEC:-$REPO/deploy/run.sh}"
WAIT_S="${PSAFE_AUTOSTART_WAIT_S:-90}"
export PSAFE_AUTOSTART=1            # run.sh: 자동 실행에서 불렸음 (수동 실행과 겹침 검사를 건너뜀)

now() { date '+%F %T'; }
has_ip() { [[ " $(hostname -I 2>/dev/null) " == *" $WANT "* ]]; }

i=0
until has_ip; do
  if [ "$i" -ge "$WAIT_S" ]; then
    echo "[autostart $(now)] 이 보드의 주소($(hostname -I 2>/dev/null | xargs))가 현장 주소 $WANT 가 아닙니다 -> 자동 실행하지 않음"
    exit 0
  fi
  sleep 1
  i=$((i + 1))
done
echo "[autostart $(now)] 현장 주소 $WANT 확인 (${i}초) -> $ROLE 실행"

if [ "$ROLE" != d ]; then
  exec "$RUN" "$ROLE" --no-pull                 # a·b·c·e: 다시 띄우기는 systemd(Restart=on-failure)가 한다
fi
while true; do                                  # d: 데스크톱 자동 실행이라 여기서 다시 띄운다
  "$RUN" d --no-pull
  code=$?
  [ "$code" -eq 0 ] && break                    # ESC 등 정상 종료면 멈춘다
  echo "[autostart $(now)] 화면이 비정상 종료(코드 $code) -> 3초 뒤 다시 시작"
  sleep 3
done
