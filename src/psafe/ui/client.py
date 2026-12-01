"""출력 프로그램 (Pi D). C의 상태 스트림을 받아 신호등·음성으로 그대로 출력한다 (docs/UI_SCREEN.md §4).

    python -m psafe --config config/output_d.yaml

D는 판정하지 않는다. 스스로 정하는 것은 하나뿐이다:
    C의 메시지가 stale_ms(1초) 넘게 없거나, 아직 한 번도 못 받았거나, 규격에 맞지 않으면
    -> 빨간 신호등(허가 없음) + "확인할 수 없습니다" 음성 1번.
D 프로그램 자체가 죽으면 ESP32 워치독(500 ms)이 빨간불로 바꾼다.

    rx    C의 /api/events(SSE)를 읽어 최신 메시지를 저장한다. 끊기면 reconnect_s마다 다시 연결
    main  heartbeat_ms마다 모든 출력(sink)에 현재 메시지(또는 None = 빨간 표시)를 넘긴다

화면(Chromium)은 이 프로그램을 거치지 않고 C에 직접 접속한다. 같은 규칙을 JS가 지킨다.

이 파일은 실행(OutputApp)만 맡는다:
    sink_api.py  StateSink 인터페이스 · SINKS 등록소
    sinks.py     light(ESP32) · voice          gpio_led.py  led(GPIO 직결)
    receiver.py  SSE 수신 · 끊김(stale) 판단
"""

import logging
import threading

from psafe.common.clock import Clock, RealClock
from psafe.common.config import is_output_config  # noqa: F401  (기존 import 경로 호환)
from psafe.ui import gpio_led  # noqa: F401  (led sink 등록용 import. light·voice는 아래 sinks import로 등록)
from psafe.ui.config import OutputAppConfig, OutputClientConfig, load_output_config, parse_output_config  # noqa: F401
from psafe.ui.contract import StateMessage
from psafe.ui.receiver import StateReceiver, read_events
from psafe.ui.sink_api import FAILSAFE_SIGNAL, SINKS, StateSink  # noqa: F401
from psafe.ui.sinks import LightSink, VoiceSink, signal_decision  # noqa: F401  (기존 import 경로 호환)

log = logging.getLogger("psafe.ui.client")


# ---- 실행 ------------------------------------------------------------------

class OutputApp:
    def __init__(self, cfg: OutputAppConfig, clock: Clock | None = None, sinks: list[StateSink] | None = None):
        self.cfg = cfg
        self.clock = clock or RealClock()
        self.receiver = StateReceiver(self.clock, cfg.client.stale_ms)
        inject = {"clock": self.clock}
        self.sinks = sinks if sinks is not None else [SINKS.create(s.name, inject, **s.options) for s in cfg.sinks]
        self._stop = threading.Event()
        self._wake = threading.Event()        # 새 메시지가 오면 하트비트를 기다리지 않고 바로 출력
        self.ticks = 0

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def tick(self) -> str:
        msg, reason = self.receiver.current()
        self.render_all(msg, reason)
        self.ticks += 1
        return reason

    def render_all(self, msg: StateMessage | None, reason: str) -> None:
        for s in self.sinks:
            try:
                s.render(msg, reason)
            except Exception:
                log.exception("sink %s failed", type(s).__name__)

    def run(self, max_seconds: float | None = None) -> int:
        c = self.cfg.client
        opened: list[StateSink] = []
        try:
            for s in self.sinks:
                s.open()
                opened.append(s)
            rx = threading.Thread(target=self._rx_loop, name="state-rx", daemon=True)
            rx.start()
            log.info("output client: %s, sinks %s", c.server, [type(s).__name__ for s in self.sinks])
            start = next_metrics = self.clock.now()
            last_reason = None
            while not self._stop.is_set():
                reason = self.tick()
                if reason != last_reason:
                    (log.info if reason == "ok" else log.warning)("state: %s", reason)
                    last_reason = reason
                now = self.clock.now()
                if now >= next_metrics:
                    log.info("rx %s", self.receiver.counts)
                    next_metrics = now + c.metrics_interval_s
                if max_seconds is not None and now - start >= max_seconds:
                    break
                # 다음 출력: 새 메시지가 오면 즉시(화면과 같은 때), 아니면 heartbeat_ms 뒤(끊김 감시·LED 갱신).
                # 마지막 출력 시각 기준으로만 잰다: 메시지가 자주 와도 끊김 감시가 밀리지 않게.
                self._wake.wait(c.heartbeat_ms / 1000.0)
                self._wake.clear()
        except KeyboardInterrupt:
            log.info("interrupted")
        finally:
            self._stop.set()
            self.render_all(None, "shutdown")
            for s in reversed(opened):
                try:
                    s.close()
                except Exception:
                    log.exception("sink %s close failed", type(s).__name__)
        return 0

    def _rx_loop(self) -> None:
        c = self.cfg.client
        first = True
        while not self._stop.is_set():
            self.receiver.new_connection()
            if not first:
                for s in self.sinks:
                    try:
                        s.on_reconnect()
                    except Exception:
                        log.exception("sink %s.on_reconnect failed", type(s).__name__)
            first = False
            try:
                read_events(c.server, self._on_data, self._stop)
            except Exception as e:
                log.debug("state stream: %s", e)
            self._stop.wait(c.reconnect_s)

    def _on_data(self, data: str) -> None:
        self.receiver.feed(data)
        self._wake.set()
