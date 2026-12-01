"""Pi D 출력(sink) 인터페이스와 등록소. 구현체(sinks.py, gpio_led.py)는 이 파일만 import한다."""

from abc import ABC, abstractmethod

from psafe.common.registry import Registry
from psafe.ui.contract import Signal, StateMessage

FAILSAFE_SIGNAL = Signal("red", False)


class StateSink(ABC):
    """D의 출력 하나. msg가 None이면 C의 상태를 믿을 수 없다는 뜻 -> 빨간 표시.

    render()는 heartbeat_ms마다 호출된다 (바뀔 때만이 아님). 가볍고 막히면 안 된다.
    reason: ok | connecting | link_lost | bad_message | shutdown
    """

    def open(self) -> None: ...

    @abstractmethod
    def render(self, msg: StateMessage | None, reason: str) -> None: ...

    def on_reconnect(self) -> None:
        """C와 SSE 연결이 새로 맺어졌을 때 호출된다 (C 재시작 대응, FSM_FLOW §5-6)."""

    def close(self) -> None: ...


SINKS: Registry[StateSink] = Registry("output sink")
