"""출력 Pi(D) 실행기의 음성·신호등 부분 (deploy/pi_d/output_runner.py). PyQt5 없이 검사한다.

화면 실행기(app_kiosk.py)는 화면을 띄우고, 이 모듈로 출력 프로그램(python -m psafe --config)을 함께 띄운다.
둘이 같은 판정 Pi(C)를 보도록 server를 하나로 맞추는지, 자식 프로세스를 지키고 정리하는지 확인한다.
"""

import importlib.util
import sys
import time
from pathlib import Path

import pytest

from psafe.common.config import read_yaml
from psafe.ui.client import parse_output_config

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("output_runner", REPO / "deploy" / "pi_d" / "output_runner.py")
runner = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(runner)

BASE = read_yaml(str(REPO / "config" / "output_d.yaml"))


def test_server_follows_screen_server():
    cfg = runner.build_output_config(BASE, "http://192.168.20.30:8080/")
    assert cfg["output_client"]["server"] == "http://192.168.20.30:8080"
    assert BASE["output_client"]["server"] == "http://127.0.0.1:8080"          # 원본은 그대로


def test_voice_and_led_overrides_make_a_valid_output_config():
    pins = runner.parse_pins("5, 6, 13")
    cfg = runner.build_output_config(BASE, "http://c:8080", voice_player="command", light="led",
                                     led_pins=pins, permit_pin=26)
    sinks = {s["name"]: s["options"] for s in cfg["sinks"]}
    assert "light" not in sinks                                                  # 신호등은 하나만
    assert sinks["led"] == {"backend": "gpiozero", "pins": {"red": 5, "yellow": 6, "green": 13}, "permit_pin": 26}
    assert sinks["voice"]["player"] == "command"
    assert sinks["voice"]["options"]["directory"].endswith(str(Path("assets") / "voice"))
    parse_output_config(cfg)                                                     # 출력 프로그램이 받아들이는 형식


def test_light_choices():
    mock = runner.build_output_config(BASE, "http://c:8080", light="mock")
    assert [s for s in mock["sinks"] if s["name"] == "led"][0]["options"]["backend"] == "mock"
    esp = runner.build_output_config(BASE, "http://c:8080", light="esp32", light_port="/dev/ttyUSB0")
    names = [s["name"] for s in esp["sinks"]]
    assert "light" in names and "led" not in names
    with pytest.raises(ValueError):
        runner.build_output_config(BASE, "http://c:8080", light="esp32")                # 포트 없음
    with pytest.raises(ValueError):
        runner.parse_pins("17,27")


def test_red_hold_is_harmless_without_gpio():
    logs = []
    h = runner.RedHold({"red": 17, "yellow": 27, "green": 22}, log=logs.append)
    h.hold()                    # PC·CI: gpiozero 없음 -> 아무것도 하지 않음 (예외 없음)
    h.release()


def test_log_player_has_no_options():
    cfg = runner.build_output_config(BASE, "http://c:8080", voice_player="log")
    voice = next(s for s in cfg["sinks"] if s["name"] == "voice")
    assert voice["options"] == {"player": "log", "options": {}}
    parse_output_config(cfg)


def test_output_process_restarts_and_stops(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "RESTART_DELAY_S", 0.1)
    logs = []
    p = runner.OutputProcess({"output_client": {}, "sinks": []}, log=logs.append)
    p.cmd = [sys.executable, "-c", "import time; time.sleep(0.2)"]              # 금방 끝나는 가짜 출력 프로그램
    p.poll()
    first = p.proc.pid
    time.sleep(0.4)
    p.poll()                                                                     # 종료 감지
    assert p.proc is None and p.restarts == 1
    time.sleep(0.15)
    p.poll()                                                                     # 다시 시작
    assert p.proc is not None and p.proc.pid != first
    p.cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
    p.stop(timeout=3)
    assert p.proc is None and not Path(p.config_path).exists()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG는 Linux 전용")
def test_child_dies_with_parent(tmp_path):
    """화면 실행기가 kill되어도 출력 프로그램이 남아 음성이 두 번 나오는 일이 없어야 한다."""
    import subprocess
    pidfile = tmp_path / "child.pid"
    parent = subprocess.Popen([sys.executable, "-c", f"""
import importlib.util, sys, time
spec = importlib.util.spec_from_file_location('r', r'{REPO / "deploy" / "pi_d" / "output_runner.py"}')
r = importlib.util.module_from_spec(spec); spec.loader.exec_module(r)
p = r.OutputProcess({{'sinks': []}}, log=lambda m: None)
p.cmd = [sys.executable, '-c', 'import time; time.sleep(30)']
p.poll(); open(r'{pidfile}', 'w').write(str(p.proc.pid)); time.sleep(30)
"""])
    for _ in range(50):
        if pidfile.exists() and pidfile.read_text():
            break
        time.sleep(0.1)
    child = int(pidfile.read_text())
    parent.kill()
    parent.wait()
    for _ in range(30):
        if not Path(f"/proc/{child}").exists() or "Z" in Path(f"/proc/{child}/stat").read_text().split()[2]:
            break
        time.sleep(0.1)
    alive = Path(f"/proc/{child}").exists() and "Z" not in Path(f"/proc/{child}/stat").read_text().split()[2]
    assert not alive


def test_kiosk_fallback_page_renders():
    """C에 연결 못 할 때의 빨간 화면: CSS의 %를 % 포맷으로 다루면 예외로 실행기가 죽는다 (실기에서 발견)."""
    import html
    import re
    src = (REPO / "deploy" / "pi_d" / "app_kiosk.py").read_text(encoding="utf-8")
    assert "FALLBACK_HTML %" not in src
    page = re.search(r'FALLBACK_HTML = """(.*?)"""', src, re.S).group(1)
    out = page.replace("{detail}", html.escape("http://127.0.0.1:8080/"))
    assert "확인할 수 없습니다" in out and "127.0.0.1" in out and "{detail}" not in out
    assert "def fallback_html" in src
