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
