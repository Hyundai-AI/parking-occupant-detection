"""적외선 조명 Pi(E, rpi-lhs5979): C의 HTTP 요청으로 릴레이(GPIO)를 켜고 끈다.

    python -m psafe.light                      (실기: GPIO26, 포트 8090)
    python -m psafe.light --backend mock       (PC·시험: GPIO 없이 로그만)
    deploy/run.sh e                            (현장 실행기. --install로 별칭 psafe 등록)

규격 (C 쪽: src/psafe/hub/light.py, docs/COMM_PROTOCOL.md §9.6. ESP32 펌웨어 deploy/esp32_ir_light/와 같다)
    POST /light   본문 {"on": true} 또는 {"on": false}
                  -> GPIO를 바꾼 뒤 200 {"on": true|false, "pin": 26, "uptime_ms": ..., "host": ...}
                     이 답이 C의 '켜짐 확인'이다. 본문이 잘못되면 400 {"error": "bad_body"}
    GET  /light   -> 200 현재 상태 (점검용)

안전
    * 시작할 때 끈다. 종료(Ctrl+C·SIGTERM)할 때도 끄고 끝낸다.
    * 켬 뒤 새 명령 없이 auto_off_s(30초)가 지나면 스스로 끈다 (C가 죽거나 끔 요청이 유실돼도 계속 켜져 있지 않게).
    * 프로세스가 강제로 죽으면(kill -9·전원) 마지막 핀 상태가 남을 수 있다. 릴레이는 NO(평상시 열림)에 연결해
      Pi 전원이 꺼지면 조명도 꺼지게 한다.

배선 (Pi 4 → 릴레이 모듈): 5V(물리 2번) → VCC, GND(물리 6번) → GND, GPIO26(물리 37번) → IN.
조명 전원(+) → COM, NO → 조명(+), 조명(−) → 전원(−).  Pi GPIO는 3.3 V라 5V 릴레이 모듈 중 일부는
완전히 꺼지지 않을 수 있다 (H/L 점퍼가 있으면 H, 또는 3.3 V용 모듈).
"""

from __future__ import annotations

import argparse
import json
import logging
import signal
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("psafe.light")

DEFAULT_PIN = 26
DEFAULT_PORT = 8090
DEFAULT_AUTO_OFF_S = 30.0
MAX_BODY = 1024


class _MockOutput:
    """GPIO 없이 상태만 기억한다 (PC·시험)."""

    def __init__(self, pin: int):
        self.pin, self.value = pin, False

    def on(self):
        self.value = True

    def off(self):
        self.value = False

    def close(self):
        pass


def _gpio_output(pin: int, active_high: bool):
    from gpiozero import OutputDevice              # Pi: sudo apt install -y python3-gpiozero python3-lgpio
    return OutputDevice(pin, active_high=active_high, initial_value=False)


class IrLight:
    """릴레이 한 개. 스레드 안전. 켬 뒤 auto_off_s가 지나면 끈다 (tick()을 주기적으로 불러야 함)."""

    def __init__(self, pin: int = DEFAULT_PIN, active_high: bool = True, backend: str = "gpiozero",
                 auto_off_s: float = DEFAULT_AUTO_OFF_S, clock=time.monotonic):
        if backend not in ("gpiozero", "mock"):
            raise ValueError(f"backend must be gpiozero or mock, got {backend!r}")
        if not auto_off_s > 0:
            raise ValueError("auto_off_s must be > 0")
        self.pin, self.backend, self.auto_off_s = pin, backend, auto_off_s
        self._clock = clock
        self._out = _MockOutput(pin) if backend == "mock" else _gpio_output(pin, active_high)
        self._lock = threading.Lock()
        self._on = False
        self._last_cmd = clock()
        self._started = clock()
        self._out.off()

    @property
    def on(self) -> bool:
        with self._lock:
            return self._on

    def set(self, on: bool, source: str = "") -> None:
        with self._lock:
            (self._out.on if on else self._out.off)()
            self._on = on
            self._last_cmd = self._clock()
        log.info("[light] %s%s", "ON" if on else "OFF", f" (from {source})" if source else "")

    def tick(self) -> None:
        with self._lock:
            if not self._on or self._clock() - self._last_cmd < self.auto_off_s:
                return
            self._out.off()
            self._on = False
        log.warning("[light] auto OFF (no command for %.0fs)", self.auto_off_s)

    def state(self) -> dict:
        with self._lock:
            return {"on": self._on, "pin": self.pin, "uptime_ms": int((self._clock() - self._started) * 1000),
                    "host": socket.gethostname()}

    def close(self) -> None:
        with self._lock:
            self._out.off()
            self._on = False
            self._out.close()
        log.info("[light] OFF (shutdown)")


def parse_on(body: bytes) -> bool | None:
    """{"on": true|false|1|0} -> bool. 그 밖은 None."""
    try:
        data = json.loads(body.decode("utf-8") or "null")
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict) or "on" not in data:
        return None
    v = data["on"]
    if isinstance(v, bool):
        return v
    if isinstance(v, int) and v in (0, 1):
        return bool(v)
    return None


def make_handler(light: IrLight):
    class Handler(BaseHTTPRequestHandler):
        server_version = "ExitGuardLight/1"

        def log_message(self, fmt, *args):         # 기본 접속 로그는 끈다 (켬·끔은 IrLight가 찍음)
            pass

        def _send(self, code: int, obj: dict) -> None:
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.split("?")[0] in ("/light", "/"):
                self._send(200, light.state())
            else:
                self._send(404, {"error": "not_found"})

        def do_POST(self):
            if self.path.split("?")[0] != "/light":
                self._send(404, {"error": "not_found"})
                return
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if not 0 <= n <= MAX_BODY:
                self._send(400, {"error": "bad_body"})
                return
            on = parse_on(self.rfile.read(n))
            if on is None:
                self._send(400, {"error": "bad_body"})
                return
            light.set(on, self.client_address[0])
            self._send(200, light.state())                 # GPIO를 바꾼 뒤에 답한다 = C의 '켜짐 확인'

    return Handler


class LightServer:
    """HTTP 서버 + 자동 꺼짐 감시. start()/close()로 시험에서도 쓴다 (port=0이면 빈 포트)."""

    def __init__(self, light: IrLight, host: str = "0.0.0.0", port: int = DEFAULT_PORT):
        self.light = light
        ThreadingHTTPServer.allow_reuse_address = True
        self.httpd = ThreadingHTTPServer((host, port), make_handler(light))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def _watch(self) -> None:
        while not self._stop.wait(0.2):
            self.light.tick()

    def start(self) -> "LightServer":
        for name, fn in (("light-http", self.httpd.serve_forever), ("light-auto-off", self._watch)):
            t = threading.Thread(target=fn, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        return self

    def close(self) -> None:
        self._stop.set()
        self.httpd.shutdown()
        self.httpd.server_close()
        self.light.close()


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="적외선 조명 Pi(E): HTTP로 릴레이를 켜고 끈다")
    p.add_argument("--pin", type=int, default=DEFAULT_PIN, help=f"릴레이 IN의 BCM 번호 (기본 {DEFAULT_PIN} = 물리 37번)")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"HTTP 포트 (기본 {DEFAULT_PORT})")
    p.add_argument("--bind", default="0.0.0.0")
    p.add_argument("--active-low", action="store_true", help="릴레이 모듈이 LOW에서 켜질 때")
    p.add_argument("--auto-off", type=float, default=DEFAULT_AUTO_OFF_S, help="켬 뒤 명령이 없으면 끄는 시간(초)")
    p.add_argument("--backend", choices=("gpiozero", "mock"), default="gpiozero")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s.%(msecs)03d %(levelname)-5s %(message)s",
                        datefmt="%H:%M:%S")

    light = IrLight(a.pin, active_high=not a.active_low, backend=a.backend, auto_off_s=a.auto_off)
    server = LightServer(light, a.bind, a.port).start()
    log.info("IR light server on http://%s:%d  (GPIO%d %s, %s, auto-off %.0fs). C hub_c.yaml: "
             "hub.light.url: http://<this Pi IP>:%d", a.bind, server.port, a.pin,
             "active-low" if a.active_low else "active-high", a.backend, a.auto_off, server.port)

    done = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: done.set())
    try:
        done.wait()
    finally:
        server.close()
    return 0
