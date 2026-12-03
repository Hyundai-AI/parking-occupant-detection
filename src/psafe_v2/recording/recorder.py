"""녹화기: 움직임 판정 -> (저장할 프레임만) JPEG 인코딩 -> RAM 버퍼.

노드(2단위 RecordingSource)와 오프라인 검증(5단위 psafe_lab)이 같은 Recorder를 쓴다.
그래서 현장에서 저장되는 프레임과 노트북에서 재현한 프레임이 같은 규칙으로 골라진다.

    rec = Recorder.from_config(cfg.recording)      # 오프라인이면 threaded=False
    rec.start()
    rec.offer(pkt)                    # 프레임마다 (capture 스레드에서만). 즉시 돌아온다
    frames = rec.freeze(until=t)      # 동결: 촬영 시각 <= t인 프레임을 넘긴다 (분석 스레드에서. 잠깐 기다릴 수 있음)
    rec.clear()                       # 대기 화면 복귀: 모두 버림 (어느 스레드든)
    rec.stop()

스레드 규칙:
    offer()   capture 스레드 한 곳에서만 (MotionGate는 스레드 안전하지 않다)
    freeze()  capture 스레드가 아닌 곳에서 (인코딩 큐가 빌 때까지 flush_timeout만큼 기다린다)
    clear()   어느 스레드든. 움직임 판정 초기화는 다음 offer()가 capture 스레드에서 한다
"""

import threading
from dataclasses import dataclass

from psafe.common.packets import FramePacket
from psafe_v2.config import RecordingConfig
from psafe_v2.recording.buffer import BufferedFrame, BufferStats, FrameBuffer
from psafe_v2.recording.encoder import EncoderStats, JpegEncoder
from psafe_v2.recording.motion import GateResult, MotionGate


@dataclass(frozen=True, slots=True)
class RecorderStats:
    offered: int        # 받은 프레임 수
    kept: int           # 움직임 판정으로 저장하기로 한 수 (인코딩 큐에 넣으려 한 수)
    encoder: EncoderStats
    buffer: BufferStats


@dataclass(frozen=True, slots=True)
class Frozen:
    frames: list[BufferedFrame]     # 오래된 순
    flushed: bool                   # 인코딩 큐가 시간 안에 비었나 (False면 동결 직전 프레임 일부가 빠졌을 수 있음)


class Recorder:
    def __init__(self, gate: MotionGate, buffer: FrameBuffer, encoder: JpegEncoder):
        self.gate = gate
        self.buffer = buffer
        self.encoder = encoder
        self._offered = 0
        self._kept = 0
        self._reset_gate = threading.Event()

    @classmethod
    def from_config(cls, cfg: RecordingConfig, threaded: bool = True) -> "Recorder":
        buffer = FrameBuffer(cfg.window_s, cfg.max_frames)
        return cls(
            MotionGate(cfg.small_side, cfg.motion_threshold, cfg.tail_s, cfg.max_fps),
            buffer,
            JpegEncoder(buffer, cfg.jpeg_quality, cfg.max_side, cfg.queue_size, threaded=threaded),
        )

    def start(self) -> None:
        self.encoder.start()

    def stop(self) -> None:
        self.encoder.stop()

    def offer(self, pkt: FramePacket) -> GateResult:
        """프레임 1장. capture 스레드에서만 부른다."""
        if self._reset_gate.is_set():
            self._reset_gate.clear()
            self.gate.reset()
        r = self.gate.step(pkt.image, pkt.timestamp)
        self._offered += 1
        if r.keep:
            self._kept += 1
            self.encoder.submit(pkt.seq, pkt.timestamp, pkt.image, r.motion, r.sharpness)
        return r

    def freeze(self, until: float | None = None, flush_timeout: float = 0.5) -> Frozen:
        """동결: 인코딩 중인 프레임을 잠깐 기다린 뒤, 촬영 시각 <= until인 프레임을 넘기고 버퍼에서 뺀다.
        until 뒤에 촬영된 프레임은 남아 다음 동결 몫이 된다. capture 스레드에서 부르지 않는다."""
        flushed = self.encoder.flush(flush_timeout)
        return Frozen(self.buffer.drain(until), flushed)

    def clear(self) -> None:
        """저장된 프레임과 인코딩 대기·진행 중인 프레임을 모두 버린다 (E14). 움직임 판정도 처음부터."""
        self.encoder.discard()
        self.buffer.clear()
        self._reset_gate.set()

    def stats(self) -> RecorderStats:
        return RecorderStats(self._offered, self._kept, self.encoder.stats(), self.buffer.stats())
