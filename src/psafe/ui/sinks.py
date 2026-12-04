"""Pi D 음성 출력. 신호등은 gpio_led.py (sink "led")."""

from typing import Any

from psafe.ui.contract import FAILSAFE_VOICE, StateMessage
from psafe.ui.sink_api import SINKS, StateSink
from psafe.ui.voice import PLAYERS, Player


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
            first = self._last_seq is None
            self._last_seq = msg.voice.seq
            if msg.voice.name:
                self.player.play(msg.voice.name)
            elif not first:
                self.player.stop()             # C가 음성 없는 단계로 바꿨다: 이전 단계 음성을 멈춘다

    def on_reconnect(self) -> None:
        """C가 재시작해 voice.seq가 1부터 다시 시작할 때 첫 음성을 놓치지 않도록 초기화한다.
        (C가 재시작하지 않고 Wi-Fi만 끊겼다 붙어도 현재 음성을 한 번 더 말한다 — 화면 JS와 같은 동작)"""
        self._last_seq = None

    def close(self) -> None:
        self.player.close()
