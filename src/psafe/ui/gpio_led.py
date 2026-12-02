"""신호등 LED를 출력 Pi(D)의 GPIO로 직접 켠다 (ESP32 없이). 출력 프로그램의 sink "led".

    sinks:
      - name: led
        options:
          backend: gpiozero          # gpiozero(실기 Pi) | mock(PC·테스트: 로그만)
          pins: { red: 17, yellow: 27, green: 22 }   # BCM 번호
          permit_pin: null           # 모의 운행 허가 출력(릴레이 등). signal.permit일 때만 켬
          active_high: true          # LED가 GPIO -> 저항 -> LED -> GND 이면 true
          watchdog_ms: 500

D는 판정하지 않는다. C가 보낸 signal.light(green/yellow/red/off)를 그대로 켜고, 믿을 수 없으면 빨강이다:
    * off(위저드 대기 화면에서만 contract가 허용) -> 세 색 모두 끔
    * msg 없음(연결 중·1초 끊김·규격 위반·종료) -> 빨강          (client.py가 msg=None으로 알려 줌)
    * render가 watchdog_ms 넘게 안 불림(출력 프로그램 멈춤) -> 빨강   (ESP32 워치독을 대신하는 내부 감시)
    * 종료(Ctrl+C, 실행기 종료) -> 빨강을 켠 채로 끝냄
    * 많아야 한 색만 켠다. 초록은 signal.light가 green일 때만 (contract가 EMPTY일 때만 green을 허용)

ESP32와 다른 점 (알려진 약점): 프로세스가 강제로 죽으면(kill -9, 전원) 마지막 핀 상태가 남을 수 있다.
ESP32는 별도 칩의 워치독이 500 ms 뒤 빨강으로 바꿨지만, 같은 Pi의 GPIO는 그 보호가 없다. 실행기
(deploy/pi_d/output_runner.py)가 출력 프로그램이 죽으면 다시 띄울 때까지 빨강을 켜 두어 줄이지만,
Pi 자체가 멈추면 막을 수 없다 (모의 인터록 프로토타입의 한계. ARCHITECTURE §10에 기록).
"""

import logging
import threading
from typing import Any

from psafe.common.clock import Clock
from psafe.ui.sink_api import FAILSAFE_SIGNAL, SINKS, StateSink
from psafe.ui.contract import StateMessage

log = logging.getLogger("psafe.ui.gpio_led")

COLORS = ("red", "yellow", "green")
OFF = "off"                                        # 모두 끔 (대기 화면)
DEFAULT_PINS = {"red": 17, "yellow": 27, "green": 22}


class _MockPin:
    def __init__(self, name: str):
        self.name, self.is_lit = name, False

    def on(self):
        self.is_lit = True

    def off(self):
        self.is_lit = False

    def close(self):
        pass


def _gpiozero_pin(pin: int, active_high: bool):
    from gpiozero import LED                       # Pi: sudo apt install -y python3-gpiozero python3-lgpio
    return LED(pin, active_high=active_high, initial_value=False)


@SINKS.register("led")
class LedSink(StateSink):
    def __init__(self, clock: Clock, backend: str = "gpiozero", pins: dict[str, int] | None = None,
                 permit_pin: int | None = None, active_high: bool = True, watchdog_ms: float = 500.0):
        if backend not in ("gpiozero", "mock"):
            raise ValueError(f"led backend must be gpiozero or mock, got {backend!r}")
        pins = dict(DEFAULT_PINS if pins is None else pins)
        if set(pins) != set(COLORS):
            raise ValueError(f"led pins must be exactly {COLORS}, got {sorted(pins)}")
        used = list(pins.values()) + ([permit_pin] if permit_pin is not None else [])
        if len(set(used)) != len(used):
            raise ValueError(f"led pins must be different, got {used}")
        if watchdog_ms <= 0:
            raise ValueError("watchdog_ms must be > 0")
        self.clock = clock
        self.backend = backend
        self.pin_numbers = pins
        self.permit_pin = permit_pin
        self.active_high = active_high
        self.watchdog_s = watchdog_ms / 1000.0
        self.leds: dict[str, Any] = {}
        self.permit = None
        self.color: str | None = None
        self.permitted = False
        self._lock = threading.Lock()
        self._last_render = self.clock.now()
        self._stop = threading.Event()
        self._watchdog: threading.Thread | None = None

    # ---- StateSink ---------------------------------------------------------

    def open(self) -> None:
        make = (lambda pin, name: _MockPin(name)) if self.backend == "mock" else \
            (lambda pin, name: _gpiozero_pin(pin, self.active_high))
        for c in COLORS:
            self.leds[c] = make(self.pin_numbers[c], c)
        if self.permit_pin is not None:
            self.permit = make(self.permit_pin, "permit")
        self._show("red", False, "start")                 # 켜자마자 빨강 (초록으로 시작하지 않는다)
        self._last_render = self.clock.now()
        self._watchdog = threading.Thread(target=self._watch, name="led-watchdog", daemon=True)
        self._watchdog.start()
        log.info("LED %s: %s%s", self.backend, self.pin_numbers,
                 f", permit {self.permit_pin}" if self.permit_pin is not None else "")

    def render(self, msg: StateMessage | None, reason: str) -> None:
        signal = FAILSAFE_SIGNAL if msg is None else msg.signal
        light = signal.light if signal.light in COLORS or signal.light == OFF else "red"
        permit = bool(signal.permit) and light == "green"
        self._last_render = self.clock.now()
        self._show(light, permit, reason)

    def close(self) -> None:
        self._stop.set()
        if self._watchdog is not None:
            self._watchdog.join(1.0)
        self._show("red", False, "shutdown")
        # 핀을 일부러 닫지 않는다: 프로세스가 끝날 때까지 빨강을 유지한다. 끝난 뒤 핀 상태는
        # 라이브러리·보드에 따라 꺼질 수 있다 (꺼짐 = 초록 아님. 실행기가 다시 띄우면 곧 빨강부터 켠다).

    # ---- 내부 ----------------------------------------------------------------

    def _show(self, light: str, permit: bool, reason: str) -> None:
        with self._lock:
            if not self.leds or (light, permit) == (self.color, self.permitted):
                return
            # 먼저 끄고 켠다: 순간적으로 두 색이 함께 켜지지 않게. 빨강으로 갈 때는 빨강을 먼저 켠다.
            if light == "red":
                self.leds["red"].on()
            if self.permit is not None and not permit:
                self.permit.off()
            for c in COLORS:
                if c != light:
                    self.leds[c].off()
            if light != OFF:
                self.leds[light].on()
            if self.permit is not None and permit:
                self.permit.on()
            log.info("LED %s%s (%s)", light, " +허가" if permit else "", reason)
            self.color, self.permitted = light, permit

    def _watch(self) -> None:
        tripped = False
        while not self._stop.wait(0.1):
            late = self.clock.now() - self._last_render > self.watchdog_s
            if late and not tripped:
                log.warning("LED watchdog: %.0f ms 넘게 갱신 없음 -> 빨강", self.watchdog_s * 1000)
                self._show("red", False, "watchdog")
            tripped = late
