#!/usr/bin/env bash
# 보드 가상환경을 저장소의 고정 버전(requirements/*.txt)으로 새로 만든다. 5대 모두 같은 절차·같은 이름(~/psafe-venv).
#
#   사용: deploy/setup_venv.sh <a|b|c|d|e> [--dry-run] [--yes]      (저장소 폴더에서, 각 보드에서 한 번)
#
#   1) 홈 폴더 아래(깊이 4까지: ~/project_1/저장소/.venv 포함)의 가상환경(pyvenv.cfg가 있는 폴더)을 모두 찾아 보여 준다
#   2) 확인(y)을 받으면 이 보드에서 도는 psafe를 멈추고, 찾은 가상환경을 **모두 영구 삭제**한다 (되돌릴 수 없음)
#   3) /usr/bin/python3(3.13) -m venv --system-site-packages ~/psafe-venv
#      카메라 A·B만 pip install -r requirements/node.txt (onnxruntime, opencv-python-headless 등).
#      numpy·PyYAML·picamera2·gpiozero·PyQt5는 apt 판을 그대로 쓴다 (pip로 설치하지 않음)
#   4) ~/.bashrc: 지운 가상환경을 켜는 줄·예전 PSAFE_VENV를 주석 처리하고 PSAFE_VENV=~/psafe-venv
#      자동 실행 서비스(psafe-auto)에 예전 PSAFE_VENV가 있으면 새 경로로 바꾼다
#   5) 버전 확인 (python -m psafe.tools.envcheck --strict). 다르면 실패로 끝낸다
#   6) 멈췄던 psafe-auto는 다시 켠다
#
#   --dry-run  아무것도 바꾸지 않고 할 일만 보여 준다      --yes  확인 질문 없이 진행
#   시험용 환경 변수: PSAFE_SYSTEM_PYTHON (기본 /usr/bin/python3), PSAFE_REQ_DIR (requirements 폴더)
set -u

ROLE="${1:-}"
[ $# -gt 0 ] && shift
DRY=0
YES=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY=1 ;;
    --yes) YES=1 ;;
    *) echo "[setup] 알 수 없는 옵션: $arg"; exit 2 ;;
  esac
done
case "$ROLE" in a|b|c|d|e) ;; *) echo "사용: $0 <a|b|c|d|e> [--dry-run] [--yes]"; exit 2 ;; esac

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REQ="${PSAFE_REQ_DIR:-$REPO/requirements}"
SYS_PY="${PSAFE_SYSTEM_PYTHON:-/usr/bin/python3}"
VENV="$HOME/psafe-venv"
UNIT=/etc/systemd/system/psafe-auto.service

# ---- 0) 시스템 파이썬 확인 (켜져 있는 가상환경의 python3가 아니라 OS의 것을 쓴다) ----
if ! "$SYS_PY" -c 'import sys; assert sys.version_info[:2] == (3, 13)' 2>/dev/null; then
  echo "[setup] $SYS_PY 가 Python 3.13이 아닙니다 ($("$SYS_PY" -V 2>&1)). Debian 13(trixie) 기본 파이썬이 필요합니다"
  exit 1
fi

# ---- 1) 지울 가상환경 찾기 ----
mapfile -t VENVS < <(find "$HOME" -maxdepth 4 -name pyvenv.cfg -printf '%h\n' 2>/dev/null | sort)
echo "[setup] 보드 역할: $ROLE   저장소: $REPO"
echo "[setup] 새 가상환경: $VENV  (기반 $("$SYS_PY" -V 2>&1), --system-site-packages)"
if [ "$ROLE" = a ] || [ "$ROLE" = b ]; then
  echo "[setup] pip 설치: $(grep -E '^[A-Za-z].*==' "$REQ/node.txt" | xargs)  (+ apt: $(grep -E '^[A-Za-z].*==' "$REQ/base.txt" | xargs))"
else
  echo "[setup] pip 설치: 없음 (apt 판 사용: $(grep -E '^[A-Za-z].*==' "$REQ/base.txt" | xargs))"
fi
if [ "${#VENVS[@]}" -eq 0 ]; then
  echo "[setup] 지울 가상환경: 없음"
else
  echo "[setup] 영구 삭제할 가상환경 ${#VENVS[@]}개 (되돌릴 수 없음):"
  for v in "${VENVS[@]}"; do echo "          - $v ($(du -sh "$v" 2>/dev/null | cut -f1))"; done
fi
if [ "$DRY" = 1 ]; then
  echo "[setup] --dry-run: 아무것도 바꾸지 않았습니다"
  exit 0
fi
if [ "$YES" != 1 ]; then
  read -r -p "[setup] 위 가상환경을 모두 지우고 새로 만들까요? [y/N] " ans
  case "$ans" in y|Y|yes|YES) ;; *) echo "[setup] 취소했습니다 (바뀐 것 없음)"; exit 1 ;; esac
fi

# ---- 2) 이 보드에서 도는 psafe 멈추기 (지울 가상환경을 쓰는 중일 수 있다) ----
WAS_ACTIVE=0
if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet psafe-auto 2>/dev/null; then
  sudo systemctl stop psafe-auto && WAS_ACTIVE=1 && echo "[setup] psafe-auto를 멈췄습니다 (끝나면 다시 켭니다)"
fi
pkill -f "psafe(_v2)? --config|-m psafe\.light|deploy/pi_d/app_kiosk\.py" 2>/dev/null && sleep 1

# ---- 3) 지우고 새로 만들기 ----
for v in "${VENVS[@]}"; do
  rm -rf -- "$v" && echo "[setup] 삭제: $v"
done
"$SYS_PY" -m venv --system-site-packages "$VENV" || { echo "[setup] 가상환경을 만들지 못했습니다"; exit 1; }
echo "[setup] 만듦: $VENV"
if [ "$ROLE" = a ] || [ "$ROLE" = b ]; then
  "$VENV/bin/pip" install --no-cache-dir -r "$REQ/node.txt" || { echo "[setup] pip 설치 실패 (인터넷 연결 확인)"; exit 1; }
fi

# ---- 4) ~/.bashrc · 자동 실행 서비스 ----
PYTHONPATH="$REPO/src" "$SYS_PY" -m psafe.tools.bashrc_fix --bashrc "$HOME/.bashrc" --venv "$VENV"
if [ -f "$UNIT" ] && grep -q "^Environment=PSAFE_VENV=" "$UNIT"; then
  sudo sed -i "s#^Environment=PSAFE_VENV=.*#Environment=PSAFE_VENV=$VENV#" "$UNIT" && sudo systemctl daemon-reload
  echo "[setup] psafe-auto 서비스의 PSAFE_VENV를 $VENV 로 바꿨습니다"
fi

# ---- 5) 버전 확인 ----
PYTHONPATH="$REPO/src" "$VENV/bin/python" -m psafe.tools.envcheck --role "$ROLE" --strict
CHECK=$?

# ---- 6) 다시 켜기 ----
if [ "$WAS_ACTIVE" = 1 ]; then
  sudo systemctl start psafe-auto && echo "[setup] psafe-auto를 다시 켰습니다"
fi
if [ "$CHECK" -ne 0 ]; then
  echo "[setup] 버전이 고정값과 다릅니다 (위 [env] 줄). 출력을 확인해 주세요"
  exit 1
fi
echo "[setup] 끝. 새 터미널을 열거나 'source ~/.bashrc' 뒤 평소처럼 실행 (psafe)"
[ "$ROLE" = d ] && echo "[setup] 화면 Pi: 재부팅하거나 deploy/run.sh d 로 화면을 다시 띄우세요"
exit 0
