"""출력 Pi(D) HDMI 화면 복제 (deploy/pi_d/mirror.sh)와 키오스크 화면 고르기 (deploy/pi_d/screens.py).
wlr-randr·wl-mirror는 가짜 실행 파일로 바꿔 시험한다 (보드 없이). wlr-randr 출력은 실제 D(2026-12-09)에서 받은 모양."""

import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MIRROR = REPO / "deploy" / "pi_d" / "mirror.sh"
sys.path.insert(0, str(REPO / "deploy" / "pi_d"))
from screens import ScreenInfo, pick_screen  # noqa: E402

D_RANDR = """DSI-1 "(null) (null) (DSI-1)"
  Make: (null)
  Model: (null)
  Physical size: 154x86 mm
  Enabled: {dsi}
  Modes:
    800x480 px, 60.000000 Hz (preferred, current)
  Position: 1920,0
  Transform: normal
HDMI-A-1 "HKC OVERSEAS LIMITED Google TV 0x00000001 (HDMI-A-1)"
  Make: HKC OVERSEAS LIMITED
  Physical size: 1150x650 mm
  Enabled: {hdmi}
  Modes:
    1920x1080 px, 60.000000 Hz (preferred, current)
  Position: 0,0
"""


def _exe(path: Path, body: str) -> None:
    path.write_text("#!/usr/bin/env bash\n" + body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def run_mirror(tmp_path):
    pytest.importorskip("subprocess")
    if shutil.which("bash") is None:
        pytest.skip("bash 없음")

    def go(dsi="yes", hdmi="yes", with_mirror=True, mode=None):
        b = tmp_path / "bin"
        b.mkdir(exist_ok=True)
        (tmp_path / "randr.txt").write_text(D_RANDR.format(dsi=dsi, hdmi=hdmi), encoding="utf-8")
        _exe(b / "wlr-randr", f'cat {tmp_path / "randr.txt"}\n')
        _exe(b / "pkill", "exit 1\n")
        calls = tmp_path / "mirror_calls.txt"
        if calls.exists():
            calls.unlink()
        wl = b / "wl-mirror"
        if with_mirror:
            _exe(wl, f'echo "$*" >> {calls}\n')
        elif wl.exists():
            wl.unlink()
        env = {**os.environ, "PATH": f"{b}:/usr/bin:/bin", "XDG_RUNTIME_DIR": str(tmp_path)}
        env.pop("PSAFE_D_MIRROR", None)
        if mode is not None:
            env["PSAFE_D_MIRROR"] = mode
        r = subprocess.run(["bash", str(MIRROR)], env=env, capture_output=True, text=True, timeout=20)
        for _ in range(50):                         # wl-mirror는 nohup ... & 로 뜬다
            if calls.exists() or not with_mirror or r.returncode != 0:
                break
            time.sleep(0.05)
        return r, (calls.read_text().strip() if calls.exists() else None)
    return go


def test_mirrors_touchscreen_to_hdmi_on_real_d_layout(run_mirror):
    r, call = run_mirror()
    assert r.returncode == 0 and r.stdout.strip() == "DSI-1"
    assert call == "--fullscreen-output HDMI-A-1 DSI-1"


@pytest.mark.parametrize("kw", [dict(with_mirror=False), dict(hdmi="no"), dict(dsi="no"), dict(mode="off")])
def test_no_mirror_keeps_old_behaviour(run_mirror, kw):
    r, call = run_mirror(**kw)
    assert r.returncode == 1 and r.stdout.strip() == "" and call is None


def test_named_hdmi_output(run_mirror):
    assert run_mirror(mode="HDMI-A-1")[1] == "--fullscreen-output HDMI-A-1 DSI-1"
    r, call = run_mirror(mode="HDMI-A-2")                       # 없는 출력 이름이면 하지 않는다
    assert r.returncode == 1 and call is None


HDMI = ScreenInfo("HDMI-A-1", 1920, 1080)
DSI = ScreenInfo("DSI-1", 800, 480)


def test_pick_screen():
    assert pick_screen([HDMI, DSI], "") is None                 # 기본: 예전처럼 기본 화면
    assert pick_screen([DSI], "touch") is None                  # 화면이 하나면 그대로
    assert pick_screen([HDMI, DSI], "DSI-1") == 1
    assert pick_screen([HDMI, DSI], "dsi") == 1
    assert pick_screen([HDMI, DSI], "touch") == 1
    # XWayland(xcb)에서는 이름이 XWAYLAND0/1이라 맞지 않는다 -> 가장 작은 화면(터치스크린)
    assert pick_screen([ScreenInfo("XWAYLAND0", 1920, 1080), ScreenInfo("XWAYLAND1", 800, 480)], "DSI-1") == 1
    assert pick_screen([ScreenInfo("XWAYLAND1", 800, 480), ScreenInfo("XWAYLAND0", 1920, 1080)], "DSI-1") == 0


# ---- run.sh d 전체 순서 (2026-12-10 실기): HDMI 끄기 -> 키오스크(터치스크린 하나일 때) -> HDMI 켜기 + 복제 ----
# 가짜 wlr-randr가 출력 상태(켜짐·위치)를 파일에 두고, 가짜 파이썬(키오스크)은 뜨는 순간의 HDMI 상태를 적는다.

FAKE_RANDR = r'''
S="$STATE"
if [ "${1:-}" = --output ]; then
  out="$2"; shift 2
  while [ $# -gt 0 ]; do
    case "$1" in
      --off) echo no > "$S/$out.en" ;;
      --on) echo yes > "$S/$out.en" ;;
      --pos) echo "$2" > "$S/$out.pos"; shift ;;
    esac
    shift
  done
  echo "randr $out $(cat "$S/$out.en") $(cat "$S/$out.pos" 2>/dev/null)" >> "$S/events"
  exit 0
fi
if [ -f "$S/hdmi_later" ]; then                     # n번 조회한 뒤 데스크톱이 HDMI를 켠다 (한 번만)
  n=$(cat "$S/hdmi_later")
  if [ "$n" -le 0 ]; then echo yes > "$S/HDMI-A-1.en"; rm -f "$S/hdmi_later"; else echo $((n - 1)) > "$S/hdmi_later"; fi
fi
printf 'DSI-1 "(null) (null) (DSI-1)"\n  Enabled: yes\n  Modes:\n    800x480 px, 60.0 Hz (preferred, current)\n  Position: %s\n' "$(cat "$S/DSI-1.pos")"
if [ -f "$S/HDMI-A-1.en" ]; then
  printf 'HDMI-A-1 "Google TV (HDMI-A-1)"\n  Enabled: %s\n  Modes:\n    1920x1080 px, 60.0 Hz (preferred, current)\n  Position: %s\n' "$(cat "$S/HDMI-A-1.en")" "$(cat "$S/HDMI-A-1.pos")"
fi
'''

FAKE_PY = r'''
case "${1:-}" in -c|-m) exit 0 ;; esac
echo "kiosk start hdmi=$(cat "$STATE/HDMI-A-1.en" 2>/dev/null || echo none) qpa=${QT_QPA_PLATFORM:-} screen=${PSAFE_KIOSK_SCREEN:-}" >> "$STATE/events"
sleep "${KIOSK_LIFE:-4}"
echo "kiosk exit" >> "$STATE/events"
exit 3
'''


@pytest.fixture
def run_d(tmp_path):
    if shutil.which("bash") is None:
        pytest.skip("bash 없음")

    def go(hdmi="yes", drm="connected", kiosk_life=4, delay=2, hdmi_later=None):
        st = tmp_path / "state"
        st.mkdir(exist_ok=True)
        for f in st.iterdir():
            f.unlink()
        (st / "DSI-1.pos").write_text("1920,0")
        if hdmi is not None:
            (st / "HDMI-A-1.en").write_text(hdmi)
            (st / "HDMI-A-1.pos").write_text("0,0")
        if hdmi_later is not None:
            (st / "hdmi_later").write_text(str(hdmi_later))
        (st / "drm_status").write_text(drm)
        b = tmp_path / "bin"
        b.mkdir(exist_ok=True)
        _exe(b / "wlr-randr", FAKE_RANDR)
        _exe(b / "wl-mirror", f'echo "mirror $*" >> {st}/events\nsleep 30\n')
        _exe(b / "pkill", "exit 1\n")
        venv = tmp_path / "venv"
        (venv / "bin").mkdir(parents=True, exist_ok=True)
        _exe(venv / "bin" / "python", FAKE_PY)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PSAFE_", "QT_"))}
        env.update(PATH=f"{b}:/usr/bin:/bin", STATE=str(st), HOME=str(tmp_path), XDG_RUNTIME_DIR=str(tmp_path),
                   PSAFE_VENV=str(venv), PSAFE_D_MIRROR_DELAY=str(delay), KIOSK_LIFE=str(kiosk_life),
                   PSAFE_D_DRM_GLOB=str(st / "drm_status"), PSAFE_D_HDMI_WAIT="5", QT_QPA_PLATFORM="wayland")
        r = subprocess.run(["bash", str(REPO / "deploy" / "run.sh"), "d", "--no-pull"], env=env,
                           capture_output=True, text=True, timeout=60)
        ev = (st / "events").read_text().splitlines() if (st / "events").exists() else []
        subprocess.run(["pkill", "-f", f"{st}/events"], capture_output=True)   # 남은 가짜 wl-mirror 정리
        return r, ev
    return go


def test_run_d_starts_kiosk_with_hdmi_off_then_mirrors(run_d):
    r, ev = run_d()
    assert ev[0] == "randr HDMI-A-1 no 0,0"                                   # 1) HDMI 잠시 끔
    assert ev[1] == "kiosk start hdmi=no qpa=xcb screen=DSI-1"                 # 2) 터치스크린 하나일 때 키오스크
    assert ev[2] == "randr HDMI-A-1 yes 800,0"                                 # 3) 터치스크린 오른쪽에 다시 켬
    assert ev[3] == "mirror --fullscreen-output HDMI-A-1 DSI-1"                # 4) 복제
    assert ev[4] == "kiosk exit" and r.returncode == 3                         # 키오스크 종료 코드를 그대로 돌려줌
    assert "QT_QPA_PLATFORM=wayland -> xcb" in r.stdout


def test_run_d_kiosk_dies_early_turns_hdmi_back_on_without_mirror(run_d):
    r, ev = run_d(kiosk_life=0, delay=3)
    assert ev[:3] == ["randr HDMI-A-1 no 0,0", "kiosk start hdmi=no qpa=xcb screen=DSI-1", "kiosk exit"]
    assert ev[3] == "randr HDMI-A-1 yes 800,0" and not any(e.startswith("mirror") for e in ev)


def test_run_d_without_hdmi_runs_kiosk_as_before(run_d):
    r, ev = run_d(hdmi=None, drm="disconnected", kiosk_life=0)
    assert ev == ["kiosk start hdmi=none qpa=wayland screen=", "kiosk exit"]   # 복제·xcb 없이 예전처럼
    assert "복제 안 함" in r.stderr


def test_run_d_waits_for_hdmi_that_comes_up_after_boot(run_d):
    # 케이블은 꽂혀 있는데(sysfs connected) 데스크톱이 HDMI를 조금 늦게 켠 경우: 기다렸다가 같은 순서로
    r, ev = run_d(hdmi="no", hdmi_later=2, kiosk_life=6)
    assert "기다림" in r.stderr
    assert ev[:4] == ["randr HDMI-A-1 no 0,0", "kiosk start hdmi=no qpa=xcb screen=DSI-1",
                      "randr HDMI-A-1 yes 800,0", "mirror --fullscreen-output HDMI-A-1 DSI-1"]


def test_mirror_plan_reports_pair_and_touch_width(run_mirror, tmp_path):
    b = tmp_path / "bin"
    run_mirror()                                                               # 가짜 실행 파일 준비
    env = {**os.environ, "PATH": f"{b}:/usr/bin:/bin", "XDG_RUNTIME_DIR": str(tmp_path)}
    env.pop("PSAFE_D_MIRROR", None)
    r = subprocess.run(["bash", str(MIRROR), "plan"], env=env, capture_output=True, text=True, timeout=20)
    assert r.returncode == 0 and r.stdout.strip() == "DSI-1 HDMI-A-1 800"
