#!/usr/bin/env bash
# 보드 실행을 한 줄로.   사용: deploy/run.sh <a|b|c|d|e> [--no-pull] [--install]   (카메라 A·B, 판정 C, 화면 D, 조명 E)
#                        위저드 초기화: deploy/run.sh reset   (어느 보드·노트북에서든. C에 관리자 초기화를 보낸다.
#                                   옵션 없음. C 주소가 기본값과 다르면 PSAFE_C_IP=<C_IP> deploy/run.sh reset)
#
#   1) 최신 코드 받기 (git pull --ff-only. 설정 파일의 로컬 수정(IP·crop·roi)은 autostash로 지킨다)
#   2) 카메라(a·b): 설정의 link.hub · evidence.url 두 곳을 C 주소로 채운다 (C_IP 자리표시자든 예전 IP든)
#   e = 적외선 조명 Pi(rpi-lhs5979): C의 HTTP로 릴레이를 켜고 끈다 (python -m psafe.light, GPIO26·포트 8090)
#   3) 가상환경 ~/psafe-venv(deploy/setup_venv.sh로 만듦)로 실행한다 (PYTHONPATH=src라 psafe를 pip로 설치하지 않음).
#      실행 전에 라이브러리 버전이 requirements/*.txt와 같은지 한 줄로 찍는다 (다르면 경고만, 실행은 그대로)
#
#   --no-pull   코드를 받지 않고 바로 실행 (인터넷이 없을 때)
#   --install   ~/.bashrc에 별칭 'psafe'를 등록한다. 다음부터는 새 터미널에서 psafe 만 치면 된다
#
# 환경 변수: PSAFE_C_IP  C 주소 (기본 192.168.20.42)
#            PSAFE_VENV  가상환경을 직접 지정 (기본 ~/psafe-venv)
#            PSAFE_D_MIRROR  (d) HDMI 화면 복제: auto(기본, wl-mirror가 있고 DSI·HDMI가 둘 다 켜졌을 때) | off | <HDMI 출력 이름>
#            PSAFE_D_MIRROR_DELAY  (d) 키오스크를 터치스크린에 띄운 뒤 HDMI를 다시 켜고 복제를 시작할 때까지 초 (기본 12)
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

# ---- 위저드 초기화 (관리자 초기화). 코드를 받거나 실행하지 않고 C에 요청만 보낸다 ----
if [ "$ROLE" = reset ]; then
  if [ $# -gt 0 ]; then                # --install·--no-pull을 붙여도 조용히 초기화하지 않는다
    echo "[run] reset에는 옵션을 붙이지 않습니다 (받은 것: $*). C 주소는 PSAFE_C_IP=<C_IP> $0 reset"; exit 2
  fi
  URL="http://${C_IP}:8080/api/wizard/admin_reset"
  echo "[run] 관리자 초기화: $URL"
  if ! resp=$(curl -sS --max-time 5 -X POST "$URL" -H "Content-Type: application/json" -d "{}" -w $'\n%{http_code}'); then
    echo "[run] C에 연결하지 못했습니다 (C가 켜져 있는지, PSAFE_C_IP=${C_IP}가 맞는지 확인)"; exit 1
  fi
  code="${resp##*$'\n'}"
  body="${resp%$'\n'*}"
  body="${body%$'\r'}"                 # Windows curl이 빈 본문 뒤에 남기는 \r
  echo "[run] 응답: HTTP $code $body"
  compact="${body//[[:space:]]/}"      # JSON 공백 형식이 바뀌어도 같게 판정
  case "$code:$compact" in
    200:*'"accepted":true'*)  echo "[run] 위저드를 초기화해 대기 화면으로 돌아갔습니다"; exit 0 ;;
    200:*'"accepted":false'*) echo "[run] 이미 로고 대기 화면입니다"; exit 0 ;;
    *) echo "[run] 처리하지 못했습니다 (404 = C의 위저드가 꺼져 있음, 503 = C가 바쁨: 잠시 뒤 다시)"; exit 1 ;;
  esac
fi

case "$ROLE" in
  a|b)     CFG="config/field/node_${ROLE}.yaml"; NEED="import onnxruntime, cv2, numpy, yaml" ;;
  c)       CFG="config/field/hub_c.yaml";        NEED="import numpy, yaml" ;;
  d)       CFG="";                               NEED="import yaml; from PyQt5.QtWebEngineWidgets import QWebEngineView" ;;
  e)       CFG="";                               NEED="import gpiozero" ;;
  *) echo "사용: $0 <a|b|c|d|e> [--no-pull] [--install]"
     echo "      $0 reset            (위저드 초기화. C 주소: PSAFE_C_IP=<C_IP> $0 reset)"; exit 2 ;;
esac

if [ "$INSTALL" = 1 ]; then
  touch "$HOME/.bashrc"
  sed -i '/^alias psafe=/d' "$HOME/.bashrc"
  echo "alias psafe='$REPO/deploy/run.sh $ROLE'" >> "$HOME/.bashrc"
  echo "[run] 등록했습니다: 새 터미널에서 'psafe' (이 터미널에서는 먼저 'source ~/.bashrc')"
  exit 0
fi

# ---- 자동 실행(deploy/autostart)과 겹치지 않게: 이미 서비스로 돌고 있으면 두 번째를 띄우지 않는다 ----
# (두 개가 뜨면 C는 포트, A·B는 카메라, E는 GPIO가 겹친다. D 화면은 아래에서 기존 창을 끄고 바꾼다)
if [ -z "${PSAFE_AUTOSTART:-}" ] && [ "$ROLE" != d ] && command -v systemctl >/dev/null 2>&1 \
   && systemctl is-active --quiet psafe-auto 2>/dev/null; then
  echo "[run] 이 보드는 이미 자동 실행(psafe-auto)으로 돌고 있습니다.  로그 보기: journalctl -u psafe-auto -f"
  echo "      다시 시작: sudo systemctl restart psafe-auto      직접 실행하려면 먼저: sudo systemctl stop psafe-auto"
  exit 1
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
if [ "$ROLE" = c ] && grep -qE "(^|[^A-Z])(A|B)_IP:" "$CFG"; then
  echo "[run] 경고: $CFG 에 A_IP/B_IP 자리표시자가 남아 있습니다 (카메라 IP를 넣어 주세요)"
fi

# ---- 3) 가상환경 찾기 ----
# 5대 모두 ~/psafe-venv 하나 (2026-12-08 통일, deploy/setup_venv.sh). 예전 이름(eg, .venv, MockOndeviceProject 등)은 찾지 않는다
CANDS=()
[ -n "${PSAFE_VENV:-}" ] && CANDS+=("$PSAFE_VENV")
CANDS+=("$HOME/psafe-venv")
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
  echo "      가상환경 새로 만들기: deploy/setup_venv.sh $ROLE"
  exit 1
fi
echo "[run] 파이썬: $PY"
export PYTHONPATH="$REPO/src${PYTHONPATH:+:$PYTHONPATH}"
"$PY" -m psafe.tools.envcheck --role "$ROLE" 2>/dev/null || true   # 버전 한 줄 (다르면 경고만)

# ---- 실행 ----
if [ "$ROLE" = d ]; then
  # SSH에서 실행해도 D에 연결된 화면에 띄운다
  export DISPLAY="${DISPLAY:-:0}"
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
  export WAYLAND_DISPLAY="${WAYLAND_DISPLAY:-wayland-0}"
  export PYTHONUNBUFFERED=1            # 키오스크 시작 줄(디스플레이 등)이 자동 실행 로그에 바로 남게
  # 이미 떠 있는 키오스크를 끈다. 2초 기다리는 것은 그 키오스크를 띄운 이전 run.sh가 정리(복제 끄기·HDMI 다시 켜기)를
  # 마친 뒤에 아래에서 HDMI를 끄기 위해서다 (이전 run.sh는 1초마다 키오스크가 살아 있는지 본다)
  pkill -f "deploy/pi_d/app_kiosk.py" 2>/dev/null && sleep 2
  # HDMI 모니터가 함께 꽂혀 있으면 7인치 터치스크린(DSI) 화면을 HDMI에 복제하고, 키오스크는 터치스크린에 띄운다
  # (wl-mirror가 있을 때만. 끄려면 PSAFE_D_MIRROR=off. deploy/pi_d/mirror.sh)
  # 순서가 중요하다 (2026-12-10 실기): HDMI를 켠 채 키오스크를 띄우면 화면 배치에 따라 데스크톱이 키오스크를
  # HDMI에 붙였다. 그래서 1) HDMI를 잠시 끄고 2) 터치스크린 하나만 있을 때 키오스크를 띄워 거기에 고정한 뒤
  # 3) 몇 초 뒤(PSAFE_D_MIRROR_DELAY, 기본 12초) HDMI를 터치스크린 오른쪽에 다시 켜고 복제를 시작한다.
  if plan=$(bash "$REPO/deploy/pi_d/mirror.sh" plan); then
    read -r M_DSI M_HDMI M_X <<<"$plan"
    export PSAFE_KIOSK_SCREEN="${PSAFE_KIOSK_SCREEN:-$M_DSI}"
    # Qt5는 XWayland(xcb)로 띄운다 (예전 start_kiosk.sh와 같은 방식). 데스크톱·로그인 환경이
    # QT_QPA_PLATFORM=wayland를 미리 넣어 두는 경우가 있어 덮어쓴다 (2026-12-09 실기). 다른 값은 PSAFE_KIOSK_QPA로.
    [ -n "${QT_QPA_PLATFORM:-}" ] && [ "$QT_QPA_PLATFORM" != xcb ] && echo "[run] QT_QPA_PLATFORM=$QT_QPA_PLATFORM -> ${PSAFE_KIOSK_QPA:-xcb} (복제 중에는 터치스크린 배치를 위해 바꿈)"
    export QT_QPA_PLATFORM="${PSAFE_KIOSK_QPA:-xcb}"
    bash "$REPO/deploy/pi_d/mirror.sh" hide "$M_HDMI"
    echo "[run] 화면: http://${C_IP}:8080 (터치스크린 ${M_DSI}에 먼저 띄운 뒤 ${M_HDMI}에 복제)"
    "$PY" deploy/pi_d/app_kiosk.py --server "http://${C_IP}:8080" &
    KPID=$!
    trap 'kill "$KPID" 2>/dev/null' TERM INT HUP
    for ((i = 0; i < ${PSAFE_D_MIRROR_DELAY:-12}; i++)); do
      kill -0 "$KPID" 2>/dev/null || break
      sleep 1
    done
    MPID=""
    if kill -0 "$KPID" 2>/dev/null; then
      MPID=$(bash "$REPO/deploy/pi_d/mirror.sh" show "$M_DSI" "$M_HDMI" "$M_X")
    else
      bash "$REPO/deploy/pi_d/mirror.sh" unhide "$M_HDMI" "$M_X"      # 키오스크가 먼저 꺼짐: TV만 다시 켠다
    fi
    wait "$KPID"
    RC=$?
    [ -n "$MPID" ] && kill "$MPID" 2>/dev/null                        # 이 실행이 띄운 복제만 끈다
    echo "[run] 키오스크 종료 (코드 $RC)"
    exit "$RC"
  fi
  echo "[run] 화면: http://${C_IP}:8080"
  exec "$PY" deploy/pi_d/app_kiosk.py --server "http://${C_IP}:8080"
fi
if [ "$ROLE" = e ]; then
  # 조명 Pi: 옵션은 PSAFE_LIGHT_ARGS로 (예: PSAFE_LIGHT_ARGS="--active-low" 또는 "--pin 17")
  pkill -f "python.* -m psafe\.light" 2>/dev/null && sleep 1
  echo "[run] 적외선 조명 서버 (C의 hub.light.url: http://$(hostname -I | awk '{print $1}'):8090)"
  # shellcheck disable=SC2086
  exec "$PY" -m psafe.light ${PSAFE_LIGHT_ARGS:-}
fi
echo "[run] 실행: $CFG"
# 측면 카메라(a·b)는 psafe_v2 진입점으로 실행한다. 2026-12-07 팀 결정으로 녹화·사후 분석을 지워 psafe 노드와 같다 (실시간 YOLO만).
case "$ROLE" in
  a|b) exec "$PY" -m psafe_v2 --config "$CFG" ;;
esac
exec "$PY" -m psafe --config "$CFG"
