"""JPEG 인코딩을 capture 스레드 밖에서 한다.

capture 스레드(psafe.node.threaded_runner._capture_loop)가 인코딩을 기다리면 프레임이 밀려 노화된다(E-08).
그래서 submit()은 큐에 넣기만 하고 바로 돌아온다. 큐가 가득 차면 그 프레임을 버리고 센다
(버린 프레임도 시간 공백을 만들므로 분석 결과에 함께 기록한다: V2_FINAL_DESIGN §5.1 #3).

세대(generation): discard()는 큐를 비우고 세대를 올린다. 그 전에 받은 작업이 인코딩 중이었더라도
버퍼에 넣지 않는다 -> 대기 화면 복귀로 지운 세션의 프레임이 새 버퍼에 섞이지 않는다 (E14).

flush(): 큐와 인코딩 중인 작업이 모두 끝날 때까지 기다린다. 동결 직전 프레임이 아직 큐에 있어
이번 동결에서 빠지는 것을 막는다. 기다리므로 capture 스레드에서는 부르지 않는다 (분석 스레드용).

이미지 복사는 하지 않는다: FramePacket.image는 이미 capture -> worker 스레드 사이에서 공유되므로
소스가 같은 배열을 다시 쓰지 않는다는 전제가 psafe 전체에 깔려 있다.

threaded=False면 submit() 안에서 바로 인코딩한다 (오프라인 검증·테스트: 결과가 매번 같다).
"""

import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass

import cv2
import numpy as np

from psafe_v2.recording.buffer import BufferedFrame, FrameBuffer

log = logging.getLogger("psafe_v2.recording")

EncodeFn = Callable[[np.ndarray, int], bytes | None]


def resize_max_side(img: np.ndarray, max_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    if max(h, w) <= max_side:
        return img
    scale = max_side / max(h, w)
    return cv2.resize(img, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)


def encode_jpeg(img: np.ndarray, quality: int) -> bytes | None:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else None


@dataclass(frozen=True, slots=True)
class _Job:
    gen: int
    seq: int
    timestamp: float
    image: np.ndarray
    motion: float
    sharpness: float


@dataclass(frozen=True, slots=True)
class EncoderStats:
    encoded: int
    dropped: int        # 큐가 가득 차서 버린 장 수
    failed: int         # 인코딩 실패
    discarded: int      # discard()로 버린 장 수 (큐에 있던 것 + 인코딩 중이던 것)


class JpegEncoder:
    def __init__(
        self,
        buffer: FrameBuffer,
        quality: int,
        max_side: int,
        queue_size: int,
        threaded: bool = True,
        encode: EncodeFn = encode_jpeg,
    ):
        if queue_size < 1:      # Queue(maxsize=0)은 무한 큐가 된다
            raise ValueError("queue_size must be >= 1")
        if max_side < 1 or not 1 <= quality <= 100:
            raise ValueError("max_side >= 1 and 1 <= quality <= 100")
        self.buffer = buffer
        self.quality = quality
        self.max_side = max_side
        self.threaded = threaded
        self._encode = encode
        self._q: queue.Queue[_Job | None] = queue.Queue(maxsize=queue_size)
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._pending = 0           # 큐에 있거나 인코딩 중인 작업 수
        self._gen = 0
        self._encoded = self._dropped = self._failed = self._discarded = 0

    # ---- 수명 ----------------------------------------------------------------

    def start(self) -> None:
        if not self.threaded or self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="v2-encode", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        """남은 작업을 버리고 스레드를 끝낸다 (종료 시 RAM 프레임은 어차피 버린다)."""
        t, self._thread = self._thread, None
        if t is None:
            return
        self._stop.set()                  # 이후 submit()은 바로 False, _loop은 다음 작업 전에 끝난다
        self.discard()
        try:
            self._q.put_nowait(None)      # get()에서 기다리는 스레드를 깨운다
        except queue.Full:
            pass                          # 큐가 차 있으면 스레드는 깨어 있고 _stop을 본다
        t.join(timeout)
        if t.is_alive():
            log.warning("encoder thread still running after %.1f s (daemon, left behind)", timeout)

    # ---- 입력 (capture 스레드) -----------------------------------------------

    def submit(self, seq: int, timestamp: float, image: np.ndarray, motion: float, sharpness: float) -> bool:
        """바로 돌아온다. 버렸으면(큐 가득·정지 중) False."""
        if self._stop.is_set():
            return False
        with self._lock:
            job = _Job(self._gen, seq, timestamp, image, motion, sharpness)
            self._pending += 1
        if not self.threaded:
            self._process(job)
            return True
        try:
            self._q.put_nowait(job)
            return True
        except queue.Full:
            with self._lock:
                self._pending -= 1
                self._dropped += 1
                self._idle.notify_all()
            return False

    # ---- 제어 (어느 스레드든) ---------------------------------------------------

    def discard(self) -> None:
        """대기 중인 작업을 버리고 세대를 올린다. 인코딩 중인 작업도 버퍼에 들어가지 않는다."""
        with self._lock:
            self._gen += 1
            while True:
                try:
                    job = self._q.get_nowait()
                except queue.Empty:
                    break
                if job is not None:
                    self._pending -= 1
                    self._discarded += 1
            self._idle.notify_all()

    def flush(self, timeout: float) -> bool:
        """큐와 인코딩 중인 작업이 모두 끝날 때까지 기다린다. 시간 안에 끝났으면 True."""
        with self._idle:
            return self._idle.wait_for(lambda: self._pending == 0, timeout)

    def stats(self) -> EncoderStats:
        with self._lock:
            return EncoderStats(self._encoded, self._dropped, self._failed, self._discarded)

    # ---- 인코딩 (별도 스레드) --------------------------------------------------

    def _loop(self) -> None:
        while not self._stop.is_set():
            job = self._q.get()
            if job is None or self._stop.is_set():
                if job is not None:
                    self._finish(job, None, None)
                return
            self._process(job)

    def _process(self, job: _Job) -> None:
        img = data = None
        try:
            img = resize_max_side(job.image, self.max_side)
            data = self._encode(img, self.quality)
        except Exception:
            log.exception("jpeg encode failed (seq %d)", job.seq)
        self._finish(job, img, data)

    def _finish(self, job: _Job, img: np.ndarray | None, data: bytes | None) -> None:
        # 세대 확인과 버퍼 추가를 같은 락 안에서: discard()가 그 사이에 끼어들 수 없다.
        # 락 순서는 항상 encoder -> buffer (buffer는 encoder 락을 잡지 않으므로 교착 없음)
        with self._lock:
            self._pending -= 1
            if job.gen != self._gen:
                self._discarded += 1
            elif data is None or img is None:
                self._failed += 1
            else:
                h, w = img.shape[:2]
                self.buffer.add(BufferedFrame(job.seq, job.timestamp, data, w, h, job.motion, job.sharpness))
                self._encoded += 1
            self._idle.notify_all()
