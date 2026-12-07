"""적외선 조명 (ESP32 HTTP, hub/light.py). 진짜 HTTP 서버를 가짜 ESP32로 띄워 시험한다."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from psafe.common.config import ConfigError
from psafe.hub.config import LightConfig, parse_hub_config
from psafe.hub.light import HttpLight, NoLight


class FakeEsp32:
    """POST /light {"on": bool} -> 200 {"on": bool}. delay_s만큼 늦게 답하거나 down이면 연결을 끊는다."""

    def __init__(self):
        self.on = False
        self.delay_s = 0.0
        self.down = False
        self.requests: list[bool] = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if fake.down:
                    self.close_connection = True
                    return
                time.sleep(fake.delay_s)
                fake.on = bool(body.get("on"))
                fake.requests.append(fake.on)
                out = json.dumps({"on": fake.on, "pin": 26}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def esp():
    e = FakeEsp32()
    yield e
    e.close()


def wait_until(cond, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_no_light_confirms_on_immediately():
    lt = NoLight()
    assert not lt.confirmed_on()
    lt.set(True)
    assert lt.confirmed_on()
    lt.set(False)
    assert not lt.confirmed_on()


def test_http_light_on_is_confirmed_by_esp32_reply(esp):
    lt = HttpLight(esp.url, request_timeout_s=0.5, retry_s=0.05)
    try:
        assert lt.confirmed_at is None
        t0 = time.monotonic()
        lt.set(True)
        assert wait_until(lt.confirmed_on)
        assert esp.on and esp.requests[-1] is True
        assert t0 <= lt.confirmed_at <= time.monotonic()               # 답을 받은 시각 (Hub 시계 = monotonic)
        lt.set(False)
        assert not lt.confirmed_on() and lt.confirmed_at is None       # 끔을 보내는 순간 켬 확인은 사라진다
        assert wait_until(lambda: not esp.on)
    finally:
        lt.close()
    assert esp.on is False                                             # 끝낼 때 끔


def test_http_light_retries_on_until_esp32_comes_back(esp):
    esp.down = True
    lt = HttpLight(esp.url, request_timeout_s=0.3, retry_s=0.05)
    try:
        lt.set(True)
        time.sleep(0.4)
        assert not lt.confirmed_on()
        esp.down = False                                               # ESP32가 살아나면 다시 보낸 켬이 확인된다
        assert wait_until(lt.confirmed_on)
    finally:
        lt.close()


def test_late_on_reply_after_off_is_ignored(esp):
    esp.delay_s = 0.3
    lt = HttpLight(esp.url, request_timeout_s=1.0, retry_s=0.05)
    try:
        lt.set(True)
        time.sleep(0.05)
        lt.set(False)                                                  # 켬 답이 오기 전에 끔
        assert wait_until(lambda: esp.requests[-1:] == [False], timeout=3.0)
        assert not lt.confirmed_on()
        assert esp.on is False
    finally:
        lt.close()


def test_off_gives_up_after_retries_when_esp32_is_down(esp):
    esp.down = True
    lt = HttpLight(esp.url, request_timeout_s=0.2, retry_s=0.02, off_retries=3)
    try:
        lt.set(False)
        time.sleep(1.5)
        sent = lt.counts["sent"]
        time.sleep(0.3)
        assert lt.counts["sent"] == sent <= 4                          # 끔은 몇 번만 보내고 멈춘다 (ESP32 자동 꺼짐)
    finally:
        esp.down = False
        lt.close()


def test_light_config_validation():
    assert LightConfig().url is None
    assert LightConfig("http://192.168.20.50").url == "http://192.168.20.50"
    assert LightConfig("http://192.168.20.50/light").url == "http://192.168.20.50/light"
    assert HttpLight("http://192.168.20.50/light/").url == HttpLight("http://192.168.20.50").url == "http://192.168.20.50/light"
    for bad in ("http://ESP32_IP", "https://192.168.20.50", "192.168.20.50", "http://esp32.local",
                "http://192.168.20.50/lamp"):
        with pytest.raises(ConfigError, match="config.hub.light.url"):
            LightConfig(bad)
    with pytest.raises(ConfigError, match="confirm_timeout_s"):
        LightConfig(confirm_timeout_s=0)


def test_field_hub_config_has_light_section_off_by_default():
    from psafe.common.config import read_yaml
    data = read_yaml("config/field/hub_c.yaml")
    text = json.dumps(data).replace("A_IP", "127.0.0.2").replace("B_IP", "127.0.0.3")
    cfg = parse_hub_config(json.loads(text))
    assert cfg.hub.light.url is None and cfg.hub.light.confirm_timeout_s == 10.0
