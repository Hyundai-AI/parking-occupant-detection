"""Pi D 기본 출력: 신호등(ESP32 경유)과 음성. GPIO 직결 신호등은 gpio_led.py."""

from typing import Any

from psafe.common.clock import Clock
from psafe.common.output_api import OUTPUTS, Output
from psafe.common.packets import Decision, State
from psafe.ui import esp32  # noqa: F401  (LightSink가 이름으로 만드는 serial·mock_mcu 등록)
from psafe.ui.contract import FAILSAFE_VOICE, Signal, StateMessage
from psafe.ui.sink_api import FAILSAFE_SIGNAL, SINKS, StateSink
from psafe.ui.voice import PLAYERS, Player


def signal_decision(signal: Signal, now: float) -> Decision:
    """신호등 상태 -> ESP32 프로토콜 v1 (STATE, SAFE). 전송 형식은 바꾸지 않는다.
        green + 허가 -> CLEAR + Y    green(허가 없음) -> CLEAR + N
        yellow       -> VERIFYING + N
        off          -> INIT + N        (위저드 대기 화면. 펌웨어에는 '허가 없음'으로 보인다)
        red          -> FAULT + N
    지금 펌웨어는 Y/N만 켠다 (노랑은 빨강처럼 보인다). 3색은 펌웨어가 STATE로 색을 고르면 된다."""
    state = {"green": State.CLEAR, "yellow": State.VERIFYING, "off": State.INIT}.get(signal.light, State.FAULT)
    safe = signal.permit and state == State.CLEAR
    return Decision(safe, state, f"light_{signal.light}", -1, now, now)


@SINKS.register("light")
class LightSink(StateSink):
    """신호등. ESP32 Output(serial / mock_mcu)을 감싸 하트비트마다 패킷을 보낸다.

        - name: light
          options: { output: serial, options: { port: /dev/ttyUSB0 } }
    """

    def __init__(self, clock: Clock, output: str = "mock_mcu", options: dict[str, Any] | None = None):
        self.clock = clock
        self.inner: Output = OUTPUTS.create(output, {"clock": clock}, **(options or {}))

    def open(self) -> None:
        self.inner.open()

    def render(self, msg: StateMessage | None, reason: str) -> None:
        signal = FAILSAFE_SIGNAL if msg is None else msg.signal
        self.inner.send(signal_decision(signal, self.clock.now()))

    def close(self) -> None:
        self.inner.close()


@SINKS.register("voice")
class VoiceSink(StateSink):
    """음성. C가 올린 voice.seq가 바뀔 때만 재생한다. 연결이 끊기면 link_lost를 1번.

        - name: voice
          options: { player: command, options: { directory: assets/voice } }
    """

    def __init__(self, player: str = "log", options: dict[str, Any] | None = None):
        self.player: Player = PLAYERS.create(player, None, **(options or {}))
        self._last_seq: int | None = None
        self._lost = False

    def render(self, msg: StateMessage | None, reason: str) -> None:
        if msg is None:
            if not self._lost and reason not in ("connecting", "shutdown"):
                self._lost = True
                self.player.play(FAILSAFE_VOICE)
            return
        self._lost = False
        if msg.voice.seq != self._last_seq:
            self._last_seq = msg.voice.seq
            if msg.voice.name:
                self.player.play(msg.voice.name)

    def on_reconnect(self) -> None:
        """C가 재시작해 voice.seq가 1부터 다시 시작할 때 첫 음성을 놓치지 않도록 초기화한다.
        (C가 재시작하지 않고 Wi-Fi만 끊겼다 붙어도 현재 음성을 한 번 더 말한다 — 화면 JS와 같은 동작)"""
        self._last_seq = None

    def close(self) -> None:
        self.player.close()
