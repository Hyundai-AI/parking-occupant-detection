"""적외선 조명 Pi(E) 서버: C의 HttpLight와 실제 HTTP로 주고받는다 (GPIO는 mock)."""

import json
import time
import urllib.error
import urllib.request

import pytest

from psafe.hub.light import HttpLight
from psafe.light.server import IrLight, LightServer, main, parse_on


def wait_until(cond, timeout=3.0):
    t = time.monotonic()
    while time.monotonic() - t < timeout:
        if cond():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def srv():
    s = LightServer(IrLight(backend="mock", auto_off_s=30.0), "127.0.0.1", 0).start()
    yield s
    s.close()


def post(url, body: bytes):
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=2) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_parse_on():
    assert parse_on(b'{"on": true}') is True and parse_on(b'{"on":false}') is False
    assert parse_on(b'{"on": 1}') is True and parse_on(b'{"on": 0}') is False
    for bad in (b"", b"{}", b'{"on": "yes"}', b'{"on": 2}', b"[1]", b"not json", b"\xff"):
        assert parse_on(bad) is None


def test_post_switches_output_and_replies_state(srv):
    url = f"http://127.0.0.1:{srv.port}/light"
    code, body = post(url, b'{"on": true}')
    assert code == 200 and body["on"] is True and body["pin"] == 26
    assert srv.light._out.value is True                       # GPIO를 바꾼 뒤에 답한다
    code, body = post(url, b'{"on": false}')
    assert code == 200 and body["on"] is False and srv.light._out.value is False
    with urllib.request.urlopen(url, timeout=2) as r:          # GET = 점검
        assert json.loads(r.read())["on"] is False


def test_bad_requests_do_not_touch_output(srv):
    url = f"http://127.0.0.1:{srv.port}/light"
    assert post(url, b'{"on": "yes"}') == (400, {"error": "bad_body"})
    assert post(url, b"x" * 2000)[0] == 400
    assert post(f"http://127.0.0.1:{srv.port}/lamp", b'{"on": true}')[0] == 404
    assert srv.light.on is False and srv.light._out.value is False


def test_hub_http_light_is_confirmed_by_light_pi(srv):
    """C의 실제 클라이언트(HttpLight)로: 켬 확인, 끔, 종료 시 끔."""
    lt = HttpLight(f"http://127.0.0.1:{srv.port}", request_timeout_s=1.0, retry_s=0.05)
    try:
        lt.set(True)
        assert wait_until(lt.confirmed_on) and srv.light.on
        lt.set(False)
        assert wait_until(lambda: not srv.light.on)
        lt.set(True)
        assert wait_until(lt.confirmed_on)
    finally:
        lt.close()
    assert srv.light.on is False


def test_auto_off_when_commands_stop():
    now = [0.0]
    light = IrLight(backend="mock", auto_off_s=30.0, clock=lambda: now[0])
    light.set(True)
    now[0] = 29.9
    light.tick()
    assert light.on
    light.set(True)                                            # C가 다시 켬을 보내면 시간이 처음부터
    now[0] = 59.0
    light.tick()
    assert light.on
    now[0] = 60.0
    light.tick()
    assert not light.on and light._out.value is False


def test_close_turns_off():
    light = IrLight(backend="mock")
    light.set(True)
    light.close()
    assert light._out.value is False


def test_rejects_bad_settings():
    with pytest.raises(ValueError):
        IrLight(backend="rpi")
    with pytest.raises(ValueError):
        IrLight(backend="mock", auto_off_s=0)


def test_main_runs_until_signal(monkeypatch):
    """python -m psafe.light 진입점: 시작 → SIGTERM → 끄고 끝남 (mock)."""
    import os
    import signal
    import threading
    saved = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    threading.Timer(0.5, lambda: os.kill(os.getpid(), signal.SIGTERM)).start()
    try:
        assert main(["--backend", "mock", "--port", "0", "--bind", "127.0.0.1"]) == 0
    finally:
        for s, h in saved.items():
            signal.signal(s, h)
