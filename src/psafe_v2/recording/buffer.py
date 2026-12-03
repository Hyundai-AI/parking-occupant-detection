"""녹화 프레임 RAM 버퍼 (디스크에 쓰지 않는다: 개인정보 SCENARIOS E14).

보관 규칙 (가장 새 프레임의 촬영 시각 기준이라 시계를 몰라도 된다):
    * 가장 새 프레임보다 window_s 넘게 오래된 프레임은 버린다
    * max_frames를 넘으면 가장 오래된 것부터 버린다

동결(drain)은 동결 시각까지의 프레임을 넘겨주고 버퍼에서 뺀다. 그 뒤 촬영된 프레임은 남아서
다음 동결 몫이 된다 (V2_FINAL_DESIGN §5.1 #2: 1차 동결 = 터치, 2차 동결 = 검사 요청).

인코딩 스레드가 add()하고 분석 쪽이 drain()하므로 모든 메서드는 락으로 보호한다.
"""

import threading
from collections import deque
from dataclasses import dataclass

from psafe_v2.recording.motion import TIME_EPS


@dataclass(frozen=True, slots=True)
class BufferedFrame:
    seq: int            # 원본 FramePacket.seq
    timestamp: float    # 원본 촬영 시각 (pkt.timestamp). 분석·추적은 이 값을 쓴다 (추론 시각 아님)
    jpeg: bytes
    width: int          # 저장된 JPEG 크기
    height: int
    motion: float       # 저장 시점의 움직임 점수
    sharpness: float    # 저장 시점의 선명도


@dataclass(frozen=True, slots=True)
class BufferStats:
    frames: int
    bytes: int
    pruned: int         # 시간 창·장 수 제한으로 버린 누적 장 수
    rejected: int       # 촬영 시각이 거꾸로 와서 받지 않은 누적 장 수
    oldest: float | None
    newest: float | None


class FrameBuffer:
    def __init__(self, window_s: float, max_frames: int):
        if window_s <= 0 or max_frames < 1:
            raise ValueError("window_s > 0 and max_frames >= 1")
        self.window_s = window_s
        self.max_frames = max_frames
        self._frames: deque[BufferedFrame] = deque()
        self._bytes = 0
        self._pruned = 0
        self._rejected = 0
        self._lock = threading.Lock()

    def add(self, f: BufferedFrame) -> None:
        with self._lock:
            if self._frames and f.timestamp < self._frames[-1].timestamp:
                self._rejected += 1      # 정상이라면 없음: 순서를 깨지 않도록 받지 않는다
                return
            self._frames.append(f)
            self._bytes += len(f.jpeg)
            limit = f.timestamp - self.window_s - TIME_EPS     # 정확히 window_s 경계의 프레임은 남긴다
            while self._frames and (len(self._frames) > self.max_frames or self._frames[0].timestamp < limit):
                self._pop_oldest()
                self._pruned += 1

    def drain(self, until: float | None = None) -> list[BufferedFrame]:
        """동결: 촬영 시각 <= until인 프레임(오래된 순)을 넘기고 버퍼에서 뺀다. until=None이면 전부."""
        with self._lock:
            out = []
            while self._frames and (until is None or self._frames[0].timestamp <= until + TIME_EPS):
                out.append(self._pop_oldest())
            return out

    def clear(self) -> None:
        with self._lock:
            self._frames.clear()
            self._bytes = 0

    def stats(self) -> BufferStats:
        with self._lock:
            fr = self._frames
            return BufferStats(len(fr), self._bytes, self._pruned, self._rejected,
                               fr[0].timestamp if fr else None, fr[-1].timestamp if fr else None)

    def _pop_oldest(self) -> BufferedFrame:
        old = self._frames.popleft()
        self._bytes -= len(old.jpeg)
        return old
