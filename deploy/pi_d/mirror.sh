#!/usr/bin/env bash
# 출력 Pi(D) 화면 복제: 7인치 터치스크린(DSI)을 HDMI 모니터에 그대로 비춘다 (deploy/run.sh d가 부른다).
#   - 키오스크는 터치스크린에 띄우고(조작), HDMI는 wl-mirror로 같은 화면을 보여 주기만 한다.
#   - Wayland(labwc) 데스크톱에는 화면 복제 기능이 없어 wl-mirror(sudo apt install -y wl-mirror)를 쓴다.
#   - DSI와 HDMI가 둘 다 켜져 있고 wl-mirror가 있을 때만 동작한다. 아니면 아무것도 하지 않는다 (예전 동작).
# 복제를 시작하면 터치스크린 출력 이름(예: DSI-1)을 표준 출력에 한 줄 찍고 0으로 끝난다. 하지 않으면 1.
# 환경 변수: PSAFE_D_MIRROR  auto(기본) | off | <HDMI 출력 이름, 예 HDMI-A-2>
set -u
MODE="${PSAFE_D_MIRROR:-auto}"
[ "$MODE" = off ] && { echo "[mirror] 꺼짐 (PSAFE_D_MIRROR=off)" >&2; exit 1; }
command -v wlr-randr >/dev/null 2>&1 || { echo "[mirror] wlr-randr 없음 -> 복제 안 함" >&2; exit 1; }
command -v wl-mirror >/dev/null 2>&1 || { echo "[mirror] wl-mirror 없음 -> 복제 안 함 (설치: sudo apt install -y wl-mirror)" >&2; exit 1; }

# wlr-randr 출력에서 "켜진 출력 이름" 목록 (이름 줄 다음의 'Enabled: yes')
enabled=$(wlr-randr 2>/dev/null | awk '/^[^ \t]/{name=$1} /^[ \t]+Enabled:[ \t]*yes/{print name}')
dsi=$(printf '%s\n' "$enabled" | grep -m1 '^DSI-' || true)
if [ "$MODE" = auto ]; then
  hdmi=$(printf '%s\n' "$enabled" | grep -m1 '^HDMI-' || true)
else
  hdmi=$(printf '%s\n' "$enabled" | grep -m1 -x -- "$MODE" || true)
fi
if [ -z "$dsi" ] || [ -z "$hdmi" ]; then
  echo "[mirror] 터치스크린(${dsi:-없음})·HDMI(${hdmi:-없음}) 중 하나가 없어 복제 안 함" >&2
  exit 1
fi

pkill -x wl-mirror 2>/dev/null && sleep 0.5
LOG="${XDG_RUNTIME_DIR:-/tmp}/psafe-wl-mirror.log"
nohup wl-mirror --fullscreen-output "$hdmi" "$dsi" >"$LOG" 2>&1 &
echo "[mirror] $dsi(터치) -> $hdmi 복제 시작 (wl-mirror pid $!, 로그 $LOG)" >&2
echo "$dsi"
