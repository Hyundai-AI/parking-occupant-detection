"""RecordingSource: 기존 카메라 소스를 감싸 프레임마다 녹화기에 넘기고, C의 신호로 동결한다.

psafe를 고치지 않고 끼운다 (V2_FINAL_DESIGN §5.1 #1):

    c = psafe.node.app.build(cfg)
    c.source = RecordingSource(c.source, recorder, link=c.link, clock=c.clock, on_freeze=handler)
    ThreadedRunner(c).run()           # capture 스레드가 c.source.read()를 카메라 속도로 부른다

read() (capture 스레드)가 하는 일은 짧다:
    1. 원래 소스에서 프레임을 받는다
    2. recorder.offer(pkt): 축소 흑백 차분 + (저장할 프레임이면) 인코딩 큐에 넣기
    3. FreezeTrigger로 C의 상태 변화를 본다 -> 대기 진입이면 recorder.clear(), 동결이면 작업 큐에 넣기
동결 처리(인코딩 큐 flush -> drain -> on_freeze 호출)는 별도 "v2-freeze" 스레드가 한다.
inline=True면 read() 안에서 바로 처리한다 (SyncRunner·테스트: 결과가 매번 같다).

녹화·동결의 어떤 실패도 카메라 프레임 전달을 막지 않는다: 예외는 로그만 남기고 pkt은 그대로 돌려준다.
"""

import logging
import queue
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from psafe.common.clock import Clock
from psafe.common.packets import FramePacket
from psafe.node.sources.source_api import Source
from psafe_v2.recording.buffer import BufferedFrame
from psafe_v2.recording.recorder import Recorder
from psafe_v2.recording.trigger import FreezeKind, FreezeTrigger, LinkView

log = logging.getLogger("psafe_v2.recording")


@dataclass(frozen=True, slots=True)
class FreezeEvent:
    session: int
    kind: FreezeKind
    until: float                    # 동결 시각 = 신호를 본 프레임의 촬영 시각. 이 시각까지의 프레임
    frames: list[BufferedFrame]     # 오래된 순
    flushed: bool                   # 인코딩 큐가 시간 안에 비었나
    dropped_total: int              # 지금까지 인코딩 큐가 넘쳐 버린 누적 장 수 (시간 공백 판단용)


FreezeHandler = Callable[[FreezeEvent], None]

# 동결 작업 대기열 상한. 처리(분석·디스크 저장)가 밀려도 메모리와 종료 시간이 무한히 늘지 않게 한다.
# 정상 흐름은 세션당 2건(1차·2차)이므로 4건이면 한 세션 이상 밀린 것이다
MAX_PENDING_FREEZES = 4


@dataclass(frozen=True, slots=True)
class _Job:
    session: int
    kind: FreezeKind
    until: float


class RecordingSource(Source):
    def __init__(
        self,
        inner: Source,
        recorder: Recorder,
        link: Any | None,                       # psafe.node.link.NodeLink (hub_alive·active·request만 쓴다)
        clock: Clock,
        on_freeze: list[FreezeHandler] | None = None,
        flush_timeout_s: float = 0.5,
        inline: bool = False,
        on_standby: list[Callable[[], None]] | None = None,
        on_close: list[Callable[[], None]] | None = None,
        freeze_needs_session: bool = False,
    ):
        super().__init__(clock, inner.source_id)
        self.inner = inner
        self.recorder = recorder
        self.link = link
        self.handlers = list(on_freeze or [])
        self.standby_hooks = list(on_standby or [])     # 대기 진입 시 (capture 스레드에서: 짧은 일만)
        self.close_hooks = list(on_close or [])         # 종료 시 (분석 검출기 닫기 등). 여러 번 불려도 되는 것만
        self.flush_timeout_s = flush_timeout_s
        self.inline = inline
        self.trigger = FreezeTrigger(needs_session=freeze_needs_session)
        self.analysis: Any = None               # attach_recording이 붙인 AnalysisHandler (없으면 None)
        self.freezes = 0
        self.dropped_freezes = 0                # 대기열이 가득 차 처리하지 못한 동결 수
        self._jobs: queue.Queue[_Job | None] = queue.Queue(maxsize=MAX_PENDING_FREEZES)
        self._thread: threading.Thread | None = None
        if link is None:
            log.warning("no link to C: recording runs but never freezes (standalone mode)")

    # 원래 소스의 속성(예: VideoFileSource.skipped, ThreadedRunner가 읽음)을 그대로 보여 준다
    def __getattr__(self, name: str) -> Any:
        if name == "inner":                   # __init__ 전에 불려도 무한 재귀하지 않게
            raise AttributeError(name)
        return getattr(self.inner, name)

    # ---- 수명 ----------------------------------------------------------------

    def open(self) -> None:
        try:
            self.inner.open()
        except BaseException:
            self._run_hooks(self.close_hooks)     # 카메라를 못 열면 runner가 close()를 부르지 않는다
            raise
        try:
            self.recorder.start()
            if not self.inline and self._thread is None:
                self._thread = threading.Thread(target=self._loop, name="v2-freeze", daemon=True)
                self._thread.start()
        except BaseException:
            self.recorder.stop()
            self.inner.close()                # 카메라를 연 채로 남기지 않는다
            self._run_hooks(self.close_hooks)
            raise

    def close(self) -> None:
        t, self._thread = self._thread, None
        if t is not None:
            while True:                       # 밀린 동결은 버린다 (종료 시 RAM 프레임은 어차피 지운다)
                try:
                    self._jobs.get_nowait()
                except queue.Empty:
                    break
            self._jobs.put(None)              # 방금 비웠으므로 자리가 있다 (read()는 이미 멈춘 뒤)
            t.join(self.flush_timeout_s + 2.0)
            if t.is_alive():
                log.warning("v2-freeze thread still running at close (daemon, left behind)")
        self.recorder.stop()
        self.recorder.clear()                 # 종료 시 RAM 프레임은 남기지 않는다 (E14)
        self._run_hooks(self.standby_hooks)   # 메모리의 분석 결과·사진도 (E14)
        self._run_hooks(self.close_hooks)
        self.inner.close()

    @staticmethod
    def _run_hooks(hooks: list[Callable[[], None]]) -> None:
        for hook in hooks:
            try:
                hook()
            except Exception:
                log.exception("hook %r failed", hook)

    # ---- capture 스레드 ---------------------------------------------------------

    def read(self) -> FramePacket | None:
        pkt = self.inner.read()               # SourceError는 그대로 올린다 (ThreadedRunner가 처리)
        if pkt is None:
            return None
        try:
            self.recorder.offer(pkt)
            self._check_link(pkt)
        except Exception:
            log.exception("recording failed (frame %d); camera frame passed through", pkt.seq)
        return pkt

    def _check_link(self, pkt: FramePacket) -> None:
        if self.link is None:
            return
        now = self.clock.now()
        has_session = True
        if self.trigger.needs_session:
            from psafe_v2.recap_client import hub_session
            has_session = hub_session(self.link, now) is not None
        ev = self.trigger.step(LinkView(self.link.hub_alive(now), self.link.active(now),
                                        self.link.request(now) is not None, has_session))
        if ev.standby:
            self.recorder.clear()
            self._run_hooks(self.standby_hooks)
            log.info("C standby: recording buffer cleared (session %d ended)", ev.session)
        if ev.freeze is not None:
            job = _Job(ev.session, ev.freeze, pkt.timestamp)
            log.info("freeze %s (session %d) at frame %d", ev.freeze.value, ev.session, pkt.seq)
            if self.inline:
                self._handle(job)
            else:
                try:
                    self._jobs.put_nowait(job)    # capture 스레드는 기다리지 않는다
                except queue.Full:
                    self.dropped_freezes += 1
                    log.warning("freeze %s (session %d) dropped: %d freezes still pending",
                                ev.freeze.value, ev.session, MAX_PENDING_FREEZES)

    # ---- 동결 처리 (v2-freeze 스레드 또는 inline) ----------------------------------

    def _loop(self) -> None:
        while True:
            job = self._jobs.get()
            if job is None:
                return
            try:
                self._handle(job)
            except Exception:
                log.exception("freeze handling failed (session %d %s)", job.session, job.kind.value)

    def _handle(self, job: _Job) -> None:
        frozen = self.recorder.freeze(job.until, self.flush_timeout_s)
        stats = self.recorder.stats()
        ev = FreezeEvent(job.session, job.kind, job.until, frozen.frames, frozen.flushed, stats.encoder.dropped)
        self.freezes += 1
        span = (frozen.frames[-1].timestamp - frozen.frames[0].timestamp) if frozen.frames else 0.0
        log.info("frozen %s s%d: %d frames over %.1f s, %d KB, flushed=%s, dropped_total=%d",
                 job.kind.value, job.session, len(frozen.frames), span,
                 sum(len(f.jpeg) for f in frozen.frames) // 1024, frozen.flushed, ev.dropped_total)
        for h in self.handlers:
            try:
                h(ev)
            except Exception:
                log.exception("freeze handler %r failed", h)
