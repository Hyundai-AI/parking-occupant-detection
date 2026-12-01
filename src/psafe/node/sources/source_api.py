from abc import ABC, abstractmethod

from psafe.common.clock import Clock
from psafe.common.packets import FramePacket
from psafe.common.registry import Registry


class SourceError(RuntimeError):
    """라이브 입력(카메라)이 더는 프레임을 줄 수 없음. 스트림 종료(None)와 다르다.

    ThreadedRunner는 이를 capture 스레드 오류로 보고 exit code 1로 끝낸다 -> systemd가 재시작한다.
    None을 돌려주면 "영상 파일이 끝남"과 구분되지 않아 정상 종료(exit 0)가 되고,
    Restart=on-failure로는 다시 켜지지 않는다."""


class Source(ABC):
    """프레임을 만든다. read()는 카메라처럼 다음 프레임이 올 때까지 대기한다.

    구현체는 Clock을 주입받으며, 시각 기록과 속도 조절에 반드시 이것을
    사용한다 (time.time() 금지).
    """

    def __init__(self, clock: Clock, source_id: str):
        self.clock = clock
        self.source_id = source_id

    def open(self) -> None: ...

    @abstractmethod
    def read(self) -> FramePacket | None:
        """다음 프레임. 유한한 스트림(영상 파일·시나리오)이 끝나면 None.
        라이브 입력이 고장 나면 None이 아니라 SourceError를 던진다."""

    def close(self) -> None: ...


SOURCES: Registry[Source] = Registry("source")
