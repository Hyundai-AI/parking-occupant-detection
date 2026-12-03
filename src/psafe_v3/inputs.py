"""하드웨어 입력 주입: 입구 문(셔터)·창문 열림 0/1. docs/ENTRY_WINDOW_CHECK.md

지금은 값을 주입받는다 (HTTP·시험 도구). 실제 장비가 정해지면 같은 InputState에 값을 넣는 어댑터만 추가한다
(예: GPIO 리드 스위치 -> set("door", ...), 카메라 창문 변화 감지 -> set("window", ...)).

    POST /api/input/door    본문 0 또는 1 (또는 {"value": 0|1})
    POST /api/input/window  본문 0 또는 1
    GET  /api/input         {"door": 0|1, "window": 0|1}
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("psafe_v3.inputs")
NAMES = ("door", "window")


class InputState:
    """스레드 안전한 0/1 값 묶음. 기본 0 (문 닫힘·창문 닫힘)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._v = dict.fromkeys(NAMES, False)

    def set(self, name: str, value: bool) -> None:
        if name not in NAMES:
            raise KeyError(name)
        if not isinstance(value, bool):
            raise TypeError(f"{name} must be a bool")
        with self._lock:
            if self._v[name] != value:
                log.info("input %s -> %d", name, int(value))
            self._v[name] = value

    def get(self, name: str) -> bool:
        with self._lock:
            return self._v[name]

    def snapshot(self) -> dict[str, int]:
        with self._lock:
            return {k: int(v) for k, v in self._v.items()}


def parse_value(body: bytes) -> bool:
    """'0' / '1' / {"value": 0|1} -> bool. 그 밖은 ValueError."""
    text = body.decode("utf-8", "strict").strip()
    if text in ("0", "1"):
        return text == "1"
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        obj = None
    v = obj.get("value") if isinstance(obj, dict) else None
    if type(v) is int and v in (0, 1):                # true/false·1.0은 받지 않는다
        return bool(v)
    raise ValueError(f"expected 0 or 1, got {text[:20]!r}")


class InputServer:
    """작은 HTTP 서버 (상태 서버와 다른 포트). 시험·연동용: 같은 망의 장치·노트북이 값을 넣는다."""

    def __init__(self, state: InputState, bind: tuple[str, int]):
        self.state = state
        st = state

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):     # noqa: N802 (http.server 이름)
                log.debug("http " + fmt, *args)

            def _send(self, code: int, obj: dict) -> None:
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):                       # noqa: N802
                if self.path == "/api/input":
                    self._send(200, st.snapshot())
                else:
                    self._send(404, {"ok": False, "reason": "not_found"})

            def do_POST(self):                      # noqa: N802
                parts = self.path.strip("/").split("/")
                if len(parts) != 3 or parts[:2] != ["api", "input"] or parts[2] not in NAMES:
                    self._send(404, {"ok": False, "reason": "not_found"})
                    return
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                except ValueError:
                    n = -1
                if n < 0:
                    self._send(400, {"ok": False, "reason": "bad_length"})
                    return
                if n > 64:
                    self._send(413, {"ok": False, "reason": "too_large"})
                    return
                try:
                    st.set(parts[2], parse_value(self.rfile.read(n)))
                except (ValueError, UnicodeDecodeError, json.JSONDecodeError, AttributeError) as e:
                    self._send(400, {"ok": False, "reason": str(e)})
                    return
                self._send(200, {"ok": True, **st.snapshot()})

        self._server = ThreadingHTTPServer(bind, Handler)
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        return self._server.server_address[1]

    def open(self) -> None:
        self._thread = threading.Thread(target=self._server.serve_forever, name="v3-inputs", daemon=True)
        self._thread.start()
        log.info("input server on port %d (POST /api/input/door|window 0|1)", self.port)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        if self._thread is not None:
            self._thread.join(2.0)
