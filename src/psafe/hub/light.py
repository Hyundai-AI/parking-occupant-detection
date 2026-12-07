"""적외선 조명 제어 (조명 Pi E rpi-lhs5979 또는 ESP32, HTTP). C가 위저드 단계에 맞춰 조명을 켜고 끈다 (hub/wizard.py LIGHT_ON).

    ANALYZING                  -> 켬. 조명 Pi가 켜졌다고 답해야(confirmed_on) 조명 안정 대기 뒤 분석을 시작한다
    그 밖의 모든 단계            -> 끔 (분석 결과 SAFE·WARNING·ALERT가 나오는 순간, SOS·초기화로 나갈 때도)

Hub는 값이 바뀔 때만 set()을 부르고 (C가 시작할 때 한 번 끔), 하트비트마다 confirmed_on()을 읽는다.
조명 장치가 없으면(NoLight) 켬 요청이 곧바로 확인된 것으로 친다: 예전처럼 진입 즉시 안정 대기가 시작된다.

HTTP 규격 (조명 Pi: src/psafe/light/server.py, ESP32 펌웨어: deploy/esp32_ir_light/, docs/COMM_PROTOCOL.md §9.6)
    POST http://<조명 Pi>/light   본문 {"on": true} 또는 {"on": false}   (Content-Type: application/json)
      -> 조명 Pi가 GPIO를 바꾼 뒤 200 {"on": true|false, ...}로 답한다. 답의 "on"이 요청과 같아야 확인으로 친다
    GET  http://<조명 Pi>/light   -> 200 {"on": ...}  (점검용)
"""

import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import Protocol

log = logging.getLogger("psafe.hub.light")


class LightControl(Protocol):
    def set(self, on: bool) -> None: ...

    def confirmed_on(self) -> bool:
        """마지막 요청이 '켬'이고, 장치가 켜졌다고 답했는가."""
        ...

    def close(self) -> None: ...


class NoLight:
    """조명 장치 없음 (hub.light.url이 없을 때). 켬 요청은 곧바로 확인된 것으로 친다."""

    def __init__(self) -> None:
        self._on = False

    def set(self, on: bool) -> None:
        self._on = on

    def confirmed_on(self) -> bool:
        return self._on

    def close(self) -> None:
        pass


class HttpLight:
    """조명 Pi에 HTTP로 켬/끔을 보낸다. 하트비트(200 ms)를 막지 않게 별도 스레드에서 보낸다.

    - set()은 원하는 상태만 바꾸고 바로 돌아온다. 보내는 스레드는 늘 최신 상태만 보낸다 (중간 상태는 건너뜀).
    - 켬: 장치가 켜졌다고 답할 때까지 retry_s마다 다시 보낸다 (끔으로 바뀌면 멈춤). 답을 받으면 confirmed_on() = True.
      얼마나 기다릴지는 위저드가 정한다 (hub.light.confirm_timeout_s, 넘으면 STANDBY + 점검 배너).
    - 끔: 장치가 꺼졌다고 답할 때까지 off_retries번 다시 보낸다. 그래도 안 되면 장치의 자동 꺼짐(30초)에 맡긴다.
    - 늦게 온 답은 그 사이 원하는 상태가 바뀌었으면 버린다 (세대 번호).
    """

    def __init__(self, url: str, request_timeout_s: float = 2.0, retry_s: float = 0.5, off_retries: int = 5,
                 opener=None, clock=None):
        base = url.rstrip("/")
        self.url = base if base.endswith("/light") else base + "/light"   # http://IP 와 http://IP/light 둘 다 받는다
        self.request_timeout_s = request_timeout_s
        self.retry_s = retry_s
        self.off_retries = off_retries
        self._open = opener or urllib.request.urlopen
        self._cv = threading.Condition()
        self._want: bool | None = None          # 원하는 상태 (None = 아직 없음)
        self._gen = 0                           # set()마다 1씩: 늦게 온 답 걸러내기
        self._confirmed_gen = -1                # 장치가 원하는 상태라고 답한 세대
        self._now = clock or time.monotonic     # 켬 확인 시각을 Hub 시계로 적는다
        self._confirmed_at: float | None = None
        self._closing = False
        self._last_error_log = 0.0
        self.counts = {"sent": 0, "ok": 0, "failed": 0}
        self._thread = threading.Thread(target=self._loop, name="ir-light", daemon=True)
        self._thread.start()

    # ---- Hub가 부르는 쪽 ----

    def set(self, on: bool) -> None:
        with self._cv:
            self._want = on
            self._gen += 1
            self._cv.notify_all()

    def confirmed_on(self) -> bool:
        with self._cv:
            return self._want is True and self._confirmed_gen == self._gen

    @property
    def confirmed_at(self) -> float | None:
        """지금 켬이 확인됐으면 조명 Pi 답을 받은 시각 (Hub 시계). 하트비트를 기다린 만큼 안정 대기에서 뺀다."""
        with self._cv:
            return self._confirmed_at if self._want is True and self._confirmed_gen == self._gen else None

    def close(self) -> None:
        """끝낼 때: 끔을 한 번 보내고(짧게) 스레드를 멈춘다."""
        with self._cv:
            self._closing = True
            self._cv.notify_all()
        self._thread.join(self.request_timeout_s * 2 + 1.0)
        try:
            self._send(False)
        except Exception:                        # noqa: BLE001 - 종료 중 실패는 기록만
            log.warning("IR light: final off failed (%s)", self.url)

    # ---- 보내는 스레드 ----

    def _loop(self) -> None:
        tries, tries_gen, done_gen = 0, -1, -1
        while True:
            with self._cv:
                while not self._closing and (self._want is None or done_gen == self._gen):
                    self._cv.wait()
                if self._closing:
                    return
                want, gen = self._want, self._gen
            if gen != tries_gen:
                tries_gen, tries = gen, 0
            ok = False
            try:
                ok = self._send(want)
            except Exception as e:               # noqa: BLE001 - 네트워크 오류는 재시도
                self.counts["failed"] += 1
                self._log_error(f"{'on' if want else 'off'} request failed: {type(e).__name__}: {e}")
            tries += 1
            with self._cv:
                if gen != self._gen:
                    continue                     # 보내는 동안 원하는 상태가 바뀜: 이 답은 버리고 최신 상태로
                if ok:
                    self._confirmed_gen = gen
                    self._confirmed_at = self._now()
                    done_gen = gen
                    log.info("IR light %s confirmed by device", "on" if want else "off")
                    continue
                if not want and tries >= self.off_retries:
                    done_gen = gen               # 끔은 여기까지만 (조명 Pi 자동 꺼짐에 맡김)
                    log.warning("IR light: off not confirmed after %d tries (device auto-off will turn it off)", tries)
                    continue
                self._cv.wait(self.retry_s)      # 켬은 끔으로 바뀌거나 확인될 때까지 계속

    def _send(self, on: bool) -> bool:
        body = json.dumps({"on": on}).encode()
        req = urllib.request.Request(self.url, data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        self.counts["sent"] += 1
        with self._open(req, timeout=self.request_timeout_s) as resp:
            status = getattr(resp, "status", 200)
            data = json.loads(resp.read(4096).decode() or "{}")
        if status == 200 and isinstance(data, dict) and data.get("on") is on:
            self.counts["ok"] += 1
            return True
        self.counts["failed"] += 1
        self._log_error(f"unexpected reply {status} {data!r}")
        return False

    def _log_error(self, msg: str) -> None:
        now = time.monotonic()
        if now - self._last_error_log >= 5.0:    # 재시도마다 찍지 않게 (5초에 한 번)
            self._last_error_log = now
            log.warning("IR light (%s): %s", self.url, msg)
