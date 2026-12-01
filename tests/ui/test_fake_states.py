"""Pi C 대용 시험 서버 (psafe.tools.fake_states)와 Pi D 시차 측정 (psafe.tools.sync_report)."""

import json

import pytest

from psafe.common.clock import FakeClock
from psafe.tools import sync_report
from psafe.tools.fake_hub import KeyedStateServer
from psafe.tools.fake_states import KEYS, StatePublisher
from psafe.ui.contract import from_json
from psafe.ui.output_fsm import OutState


@pytest.fixture
def pub():
    srv = KeyedStateServer(FakeClock(), bind="127.0.0.1:0", static_dir="web/screen", exterior=[])
    p = StatePublisher(srv)
    srv.hub = p
    return p


EXPECTED = {   # 키 -> (출력 상태, 색, 허가, 음성)
    "1": ("STARTING", "red", False, None),
    "2": ("CONFIRMED", "green", True, "confirmed"),
    "3": ("CHECKING", "yellow", False, "checking"),
    "4": ("OCCUPIED", "yellow", False, "occupied"),
    "5": ("OCCUPIED_BLOCKED", "red", False, "blocked"),
    "6": ("UNKNOWN", "red", False, "unknown"),
    "7": ("SHUTDOWN", "red", False, None),
    "8": ("IDLE", "green", True, None),
}


def test_all_eight_states_have_a_key():
    assert set(KEYS.values()) == set(OutState)


@pytest.mark.parametrize("key", sorted(EXPECTED))
def test_each_key_publishes_a_valid_message(pub, key):
    pub.on_key(key)
    pub.publish()
    msg = from_json(pub.server.latest())                          # 규격·안전 규칙 통과
    state, color, permit, voice = EXPECTED[key]
    assert (msg.state, msg.display.color, msg.signal.permit) == (state, color, permit)
    if voice:
        assert msg.voice.name == voice


def test_voice_seq_bumps_on_every_press(pub):
    pub.on_key("4")
    first = json.loads(pub.message())["voice"]["seq"]
    pub.on_key("4")                                                 # 같은 키 다시 -> 다시 말함
    assert json.loads(pub.message())["voice"]["seq"] == first + 1
    pub.on_key("7")                                                 # 음성 없는 상태 -> 번호 그대로
    assert json.loads(pub.message())["voice"]["seq"] == first + 1


def test_occupied_shows_action(pub):
    pub.on_key("4")
    assert json.loads(pub.message())["display"]["action"] == "check_inside"


LOG = """\
11:32:43.094 [screen] green 확인이 끝났습니다
11:32:43.115 INFO  MainThread psafe.ui.gpio_led | LED green +허가 (ok)
11:32:43.115 INFO  MainThread psafe.ui.voice | voice: confirmed
11:32:46.105 [screen] yellow 확인 중입니다
11:32:46.115 INFO  MainThread psafe.ui.gpio_led | LED yellow (ok)
11:32:46.120 INFO  MainThread psafe.ui.voice | voice: checking
11:32:49.110 [screen] yellow 차량 안에 사람이 있습니다
11:32:49.115 INFO  MainThread psafe.ui.voice | voice: occupied
"""


def test_sync_report_pairs_screen_led_voice():
    rows = sync_report.pair(sync_report.parse(LOG.splitlines()))
    assert len(rows) == 3
    assert round((rows[0]["led"].t - rows[0]["screen"].t) * 1000) == 21
    assert rows[1]["voice"].value == "checking"
    assert rows[2]["led"] is None and rows[2]["led_kept"]            # 노랑 -> 노랑: LED 그대로
    text = sync_report.report(rows)
    assert "유지" in text and "occupied +5ms" in text


# ---- 부팅 자동 실행 (--headless, deploy/pi_c/exitguard-c.service) -----------------

def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _get_state(port):
    import urllib.request
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=1) as r:
        return from_json(r.read().decode())


def _wait_state(port, want, timeout=5.0):
    import time
    end = time.monotonic() + timeout
    last = None
    while time.monotonic() < end:
        try:
            last = _get_state(port).state
            if last == want:
                return
        except OSError:
            pass
        time.sleep(0.1)
    raise AssertionError(f"state {last!r} != {want!r}")


def test_headless_server_boots_without_stdin_and_stops_on_sigterm():
    """systemd처럼 키보드(stdin) 없이 떠서 IDLE로 넘어가고, HTTP 키를 받고, 종료 신호에 SHUTDOWN 후 정상 종료."""
    import os
    import signal
    import subprocess
    import sys
    import urllib.request

    port = _free_port()
    env = dict(os.environ, PYTHONPATH="src", PYTHONUNBUFFERED="1")
    proc = subprocess.Popen(
        [sys.executable, "-m", "psafe.tools.fake_states", "--bind", f"127.0.0.1:{port}",
         "--headless", "--start", "8", "--start-delay", "0.5"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, text=True)
    try:
        _wait_state(port, "STARTING")
        _wait_state(port, "IDLE")                                     # 부팅 뒤 자동으로 초록
        urllib.request.urlopen(urllib.request.Request(
            f"http://127.0.0.1:{port}/api/test/key", data=b"5"), timeout=1).read()
        _wait_state(port, "OCCUPIED_BLOCKED")                         # 키보드 대신 HTTP 키
        assert proc.poll() is None                                    # stdin EOF로 끝나지 않음
        proc.send_signal(signal.SIGINT)                               # systemd KillSignal=SIGINT
        out, _ = proc.communicate(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0
    assert "SHUTDOWN" in out


def test_start_kiosk_reads_env_and_defaults_to_pi_c(tmp_path):
    """start_kiosk.sh: 기본 C 주소 192.168.20.42, kiosk.env로 바꿀 수 있고 빈 PSAFE_KIOSK_ARGS는 옵션을 끔."""
    import re
    from pathlib import Path

    s = Path("deploy/pi_d/start_kiosk.sh").read_text(encoding="utf-8")
    assert "http://192.168.20.42:8080" in s
    assert 'deploy/pi_d/kiosk.env' in s
    assert re.search(r'\$\{PSAFE_KIOSK_ARGS---timing --testkeys\}', s)   # ":-"가 아니라 "-": 빈 값 허용
    assert "flock -n" in s


def test_headless_server_also_stops_on_sigterm():
    import os
    import signal
    import subprocess
    import sys

    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "psafe.tools.fake_states", "--bind", f"127.0.0.1:{port}", "--headless"],
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        env=dict(os.environ, PYTHONPATH="src", PYTHONUNBUFFERED="1"))
    try:
        _wait_state(port, "STARTING")
        proc.send_signal(signal.SIGTERM)
        out, _ = proc.communicate(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
    assert proc.returncode == 0 and "SHUTDOWN" in out
