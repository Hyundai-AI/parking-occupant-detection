"""Pi D 상태 수신: C의 SSE(/api/events)를 읽고, 마지막 메시지의 신선도를 판단한다."""

import http.client
import logging
import threading
from urllib.parse import urlsplit

from psafe.common.clock import Clock
from psafe.ui.contract import ContractError, StateMessage, from_json

log = logging.getLogger("psafe.ui.client")


class StateReceiver:
    """마지막으로 받은 메시지와 받은 시각(D 시계)을 들고 있다. 판단은 current()의 신선도 검사뿐이다."""

    def __init__(self, clock: Clock, stale_ms: float = 1000.0):
        self.clock = clock
        self.stale_s = stale_ms / 1000.0
        self._lock = threading.Lock()
        self._msg: StateMessage | None = None
        self._at: float | None = None
        self._bad = False
        self._fresh = True            # 새 연결의 첫 메시지 (C가 재시작했으면 seq가 다시 작아진다)
        self.counts = {"ok": 0, "old_seq": 0, "bad_message": 0}

    def new_connection(self) -> None:
        with self._lock:
            self._fresh = True

    def feed(self, data: str) -> None:
        now = self.clock.now()
        try:
            msg = from_json(data)
        except ContractError as e:
            with self._lock:
                self._bad = True
                self.counts["bad_message"] += 1
            log.warning("bad state message: %s", e)
            return
        with self._lock:
            # 같은 연결 안에서 seq가 줄었으면 오래된 메시지다. 새 연결의 첫 메시지는 받아들인다
            # (C가 재시작하면 seq가 0부터 다시 시작한다).
            if not self._fresh and self._msg is not None and msg.seq <= self._msg.seq:
                self.counts["old_seq"] += 1
                return
            self._msg, self._at, self._bad, self._fresh = msg, now, False, False
            self.counts["ok"] += 1

    def current(self) -> tuple[StateMessage | None, str]:
        now = self.clock.now()
        with self._lock:
            if self._bad:
                return None, "bad_message"
            if self._msg is None:
                return None, "connecting"
            if now - self._at > self.stale_s:
                return None, "link_lost"
            return self._msg, "ok"


def read_events(url: str, on_data, stop: threading.Event, timeout_s: float = 2.0) -> None:
    """SSE 연결 1번. 끊기거나 timeout_s 동안 아무것도 안 오면 돌아온다 (호출한 쪽이 다시 연결)."""
    u = urlsplit(url)
    conn_cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(u.hostname, u.port, timeout=timeout_s)
    try:
        conn.request("GET", (u.path.rstrip("/") or "") + "/api/events", headers={"Accept": "text/event-stream"})
        resp = conn.getresponse()
        if resp.status != 200:
            raise ConnectionError(f"HTTP {resp.status}")
        data: list[str] = []
        while not stop.is_set():
            raw = resp.fp.readline()
            if not raw:
                return                                  # 서버가 연결을 닫음
            line = raw.decode("utf-8").rstrip("\r\n")
            if line == "":
                if data:
                    on_data("\n".join(data))
                    data = []
            elif line.startswith("data:"):
                data.append(line[5:].lstrip(" "))
            # event:, id:, 주석(:)은 쓰지 않는다
    finally:
        conn.close()
