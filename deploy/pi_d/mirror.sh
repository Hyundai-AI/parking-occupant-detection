#!/usr/bin/env bash
# 출력 Pi(D) 화면 복제: 7인치 터치스크린(DSI)을 HDMI 모니터에 그대로 비춘다 (deploy/run.sh d가 부른다).
#   - 키오스크는 터치스크린에 띄우고(조작), HDMI는 wl-mirror로 같은 화면을 보여 주기만 한다.
#   - Wayland(labwc) 데스크톱에는 화면 복제 기능이 없어 wl-mirror(sudo apt install -y wl-mirror)를 쓴다.
#   - DSI와 HDMI가 둘 다 켜져 있고 wl-mirror가 있을 때만 동작한다. 아니면 아무것도 하지 않는다 (예전 동작).
#
# 순서 (2026-12-10 실기): HDMI가 켜진 채 키오스크를 띄우면 데스크톱이 전체화면 창을 HDMI 쪽에 붙이는 일이
# 화면 배치(HDMI 0,0 / DSI 1920,0)에 따라 생겼다. 그래서 run.sh d는 아래 순서로 부른다.
#   1) mirror.sh plan              복제할 수 있는지 본다. 되면 "<DSI> <HDMI> <DSI 너비>"를 한 줄 찍고 0
#   2) mirror.sh hide <HDMI>       HDMI를 잠시 끈다 -> 키오스크는 터치스크린 하나만 보고 거기에 뜬다
#   3) (run.sh가 키오스크를 띄우고 몇 초 기다린다)
#   4) mirror.sh show <DSI> <HDMI> <x>  HDMI를 터치스크린 오른쪽(x,0)에 다시 켜고 wl-mirror 시작. pid를 찍는다
#      mirror.sh unhide <HDMI> <x>      (키오스크가 먼저 꺼졌을 때) HDMI만 다시 켠다
#   인자 없이 부르면 예전 방식(바로 복제 시작, 터치스크린 이름을 찍음)으로 동작한다.
#
# 환경 변수: PSAFE_D_MIRROR    auto(기본) | off | <HDMI 출력 이름, 예 HDMI-A-2>
#            PSAFE_D_HDMI_WAIT  부팅 직후 HDMI 케이블은 꽂혔는데(sysfs connected) 데스크톱이 아직 켜지 않았을 때
#                               기다리는 최대 초 (기본 10)
#            PSAFE_D_DRM_GLOB   HDMI 연결 상태 파일 (기본 /sys/class/drm/card*-HDMI-A-*/status, 시험용)
set -u
CMD="${1:-legacy}"
MODE="${PSAFE_D_MIRROR:-auto}"
LOG="${XDG_RUNTIME_DIR:-/tmp}/psafe-wl-mirror.log"

need_tools() {
  [ "$MODE" = off ] && { echo "[mirror] 꺼짐 (PSAFE_D_MIRROR=off)" >&2; return 1; }
  command -v wlr-randr >/dev/null 2>&1 || { echo "[mirror] wlr-randr 없음 -> 복제 안 함" >&2; return 1; }
  command -v wl-mirror >/dev/null 2>&1 || { echo "[mirror] wl-mirror 없음 -> 복제 안 함 (설치: sudo apt install -y wl-mirror)" >&2; return 1; }
}

# wlr-randr 출력에서 "켜진 출력 이름" 목록 (이름 줄 다음의 'Enabled: yes')
enabled_outputs() { wlr-randr 2>/dev/null | awk '/^[^ \t]/{name=$1} /^[ \t]+Enabled:[ \t]*yes/{print name}'; }

find_pair() {   # dsi, hdmi 변수를 채운다
  local enabled
  enabled=$(enabled_outputs)
  dsi=$(printf '%s\n' "$enabled" | grep -m1 '^DSI-' || true)
  if [ "$MODE" = auto ]; then
    hdmi=$(printf '%s\n' "$enabled" | grep -m1 '^HDMI-' || true)
  else
    hdmi=$(printf '%s\n' "$enabled" | grep -m1 -x -- "$MODE" || true)
  fi
}

hdmi_cable_connected() {   # 케이블이 꽂힌 HDMI가 있나 (데스크톱이 켰는지와 별개)
  local f
  for f in ${PSAFE_D_DRM_GLOB:-/sys/class/drm/card*-HDMI-A-*/status}; do
    [ -r "$f" ] && [ "$(cat "$f" 2>/dev/null)" = connected ] && return 0
  done
  return 1
}

dsi_width() {   # 터치스크린 현재 모드의 가로 픽셀 (못 찾으면 800)
  local w
  w=$(wlr-randr 2>/dev/null | awk -v o="$1" '/^[^ \t]/{cur=($1==o)} cur && /current/{split($1,a,"x"); print a[1]; exit}')
  echo "${w:-800}"
}

start_mirror() {   # $1 dsi $2 hdmi. pid를 찍는다
  pkill -x wl-mirror 2>/dev/null && sleep 0.5
  nohup wl-mirror --fullscreen-output "$2" "$1" >"$LOG" 2>&1 &
  local pid=$!
  echo "[mirror] $1(터치) -> $2 복제 시작 (wl-mirror pid $pid, 로그 $LOG)" >&2
  echo "$pid"
}

case "$CMD" in
  plan)
    need_tools || exit 1
    find_pair
    if [ -n "$dsi" ] && [ -z "$hdmi" ] && hdmi_cable_connected; then
      wait_s="${PSAFE_D_HDMI_WAIT:-10}"
      echo "[mirror] HDMI 케이블은 꽂혔는데 아직 켜지지 않음 -> 최대 ${wait_s}초 기다림" >&2
      for ((i = 0; i < wait_s; i++)); do
        sleep 1
        find_pair
        [ -n "$hdmi" ] && break
      done
    fi
    if [ -z "$dsi" ] || [ -z "$hdmi" ]; then
      echo "[mirror] 터치스크린(${dsi:-없음})·HDMI(${hdmi:-없음}) 중 하나가 없어 복제 안 함" >&2
      exit 1
    fi
    echo "$dsi $hdmi $(dsi_width "$dsi")"
    ;;
  hide)
    [ -n "${2:-}" ] || { echo "사용: $0 hide <HDMI>" >&2; exit 2; }
    wlr-randr --output "$2" --off && echo "[mirror] $2 잠시 끔 (키오스크를 터치스크린에 먼저 띄우려고)" >&2
    ;;
  unhide)
    [ -n "${2:-}" ] || { echo "사용: $0 unhide <HDMI> [x]" >&2; exit 2; }
    wlr-randr --output "$2" --on --pos "${3:-800},0" && echo "[mirror] $2 다시 켬 (복제 없이)" >&2
    ;;
  show)
    [ $# -ge 3 ] || { echo "사용: $0 show <DSI> <HDMI> [x]" >&2; exit 2; }
    wlr-randr --output "$3" --on --pos "${4:-800},0" || echo "[mirror] $3 켜기 실패 -> 그래도 복제를 시도" >&2
    sleep 1                                   # 출력이 켜진 뒤 wl-mirror가 그 출력을 찾도록
    start_mirror "$2" "$3"
    ;;
  legacy)                                     # 예전 방식: 바로 복제를 시작하고 터치스크린 이름을 찍는다
    need_tools || exit 1
    find_pair
    if [ -z "$dsi" ] || [ -z "$hdmi" ]; then
      echo "[mirror] 터치스크린(${dsi:-없음})·HDMI(${hdmi:-없음}) 중 하나가 없어 복제 안 함" >&2
      exit 1
    fi
    start_mirror "$dsi" "$hdmi" >/dev/null
    echo "$dsi"
    ;;
  *) echo "사용: $0 [plan | hide <HDMI> | show <DSI> <HDMI> [x] | unhide <HDMI> [x]]" >&2; exit 2 ;;
esac
