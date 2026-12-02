#!/usr/bin/env bash
# 보드 실행을 한 줄로.   사용: deploy/run.sh <a|b|rgb|c|d> [--no-pull] [--install]
#
#   1) 최신 코드 받기 (git pull --ff-only. 설정 파일의 로컬 수정(IP·crop·roi)은 autostash로 지킨다)
#   2) 카메라(a·b·rgb): 설정의 link.hub · evidence.url 두 곳을 C 주소로 채운다 (C_IP 자리표시자든 예전 IP든)
#   3) 이 보드에 있는 가상환경 중 필요한 패키지가 있는 것을 찾아 실행한다 (PYTHONPATH=src라 pip 설치가 없어도 됨)
#
#   --no-pull   코드를 받지 않고 바로 실행 (인터넷이 없을 때)
#   --install   ~/.bashrc에 별칭 'psafe'를 등록한다. 다음부터는 새 터미널에서 psafe 만 치면 된다
#
# 환경 변수: PSAFE_C_IP  C 주소 (기본 192.168.20.42)
#            PSAFE_VENV  가상환경을 직접 지정 (자동으로 못 찾을 때)
set -u

ROLE="${1:-}"
[ $# -gt 0 ] && shift
PULL=1
INSTALL=0
for arg in "$@"; do
  case "$arg" in
    --no-pull) PULL=0 ;;
    --install) INSTALL=1 ;;
    *) echo "[run] 알 수 없는 옵션: $arg"; exit 2 ;;
  esac
done

C_IP="${PSAFE_C_IP:-192.168.20.42}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

case "$ROLE" in
  a|b|rgb) CFG="config/field/node_${ROLE}.yaml"; NEED="import onnxruntime, cv2, numpy, yaml" ;;
  c)       CFG="config/field/hub_c.yaml";        NEED="import numpy, yaml" ;;
  d)       CFG="";                               NEED="import yaml; from PyQt5.QtWebEngineWidgets import QWebEngineView" ;;
  *) echo "사용: $0 <a|b|rgb|c|d> [--no-pull] [--install]"; exit 2 ;;
esac

if [ "$INSTALL" = 1 ]; then
  touch "$HOME/.bashrc"
  sed -i '/^alias psafe=/d' "$HOME/.bashrc"
  echo "alias psafe='$REPO/deploy/run.sh $ROLE'" >> "$HOME/.bashrc"
  echo "[run] 등록했습니다: 새 터미널에서 'psafe' (이 터미널에서는 먼저 'source ~/.bashrc')"
  exit 0
fi

cd "$REPO" || exit 1

# ---- 1) 최신 코드 ----
if [ "$PULL" = 1 ]; then
  echo "[run] 코드 받기 ($(git rev-parse --abbrev-ref HEAD))"
  git pull --ff-only --autostash || echo "[run] git pull 실패 -> 지금 코드로 계속합니다"
fi
echo "[run] 코드: $(git log --oneline -1)"

# ---- 2) 카메라 설정의 C 주소 ----
if [ "$ROLE" != c ] && [ -n "$CFG" ]; then
  sed -i -E \
    -e "s#^([[:space:]]*hub:[[:space:]]*)[^:[:space:]]+:#\1${C_IP}:#" \
    -e "s#(url:[[:space:]]*http://)[^:/]+(:[0-9]+/api/evidence)#\1${C_IP}\2#" \
    "$CFG"
  n=$(grep -cE "^[[:space:]]*hub:[[:space:]]*${C_IP//./\\.}:|url:[[:space:]]*http://${C_IP//./\\.}:" "$CFG")
  if [ "$n" -ne 2 ]; then
    echo "[run] $CFG 에서 C 주소 2곳(link.hub, evidence.url)을 찾지 못했습니다 ($n곳). 설정 파일을 확인해 주세요"
    exit 1
  fi
fi
if [ "$ROLE" = c ] && grep -qE "(^|[^A-Z])(A|B|RGB)_IP:" "$CFG"; then
  echo "[run] 경고: $CFG 에 A_IP/B_IP/RGB_IP 자리표시자가 남아 있습니다 (카메라 IP를 넣어 주세요)"
fi

# ---- 3) 가상환경 찾기 ----
CANDS=()
[ -n "${PSAFE_VENV:-}" ] && CANDS+=("$PSAFE_VENV")
CANDS+=("$REPO/.venv" "$HOME/psafe-venv" "$HOME/exitguard-venv" "$HOME/MockOndeviceProject/.venv" "$HOME/venvs/psafe")
PY=""
for v in "${CANDS[@]}"; do
  [ -x "$v/bin/python" ] || continue
  if "$v/bin/python" -c "import sys; assert sys.version_info >= (3, 11); $NEED" 2>/dev/null; then
    PY="$v/bin/python"; break
  fi
done
if [ -z "$PY" ] && /usr/bin/python3 -c "import sys; assert sys.version_info >= (3, 11); $NEED" 2>/dev/null; then
  PY=/usr/bin/python3
fi
if [ -z "$PY" ]; then
  echo "[run] 필요한 패키지가 있는 파이썬을 찾지 못했습니다 ($NEED)."
  echo "      찾아본 곳: ${CANDS[*]} /usr/bin/python3"
  echo "      가상환경을 직접 지정: PSAFE_VENV=~/my-venv $0 $ROLE"
  exit 1
fi
echo "[run] 파이썬: $PY"
export PYTHONPATH="$REPO/src${PYTHONPATH:+:$PYTHONPATH}"

# ---- 실행 ----
if [ "$ROLE" = d ]; then
  # SSH에서 실행해도 D에 연결된 화면에 띄운다
  export DISPLAY="${DISPLAY:-:0}"
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
  pkill -f "deploy/pi_d/app_kiosk.py" 2>/dev/null && sleep 1
  echo "[run] 화면: http://${C_IP}:8080"
  exec "$PY" deploy/pi_d/app_kiosk.py --server "http://${C_IP}:8080"
fi
echo "[run] 실행: $CFG"
exec "$PY" -m psafe --config "$CFG"
