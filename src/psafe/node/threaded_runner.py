"""ThreadedRunner: capture / worker / heartbeat / link-rx 스레드 기반 실시간 실행기."""

from __future__ import annotations

import logging
import threading
from contextlib import ExitStack
from dataclasses import replace
from typing import Callable

from psafe.common.clock import FakeClock
from psafe.common.packets import Decision, FramePacket, State, unsafe
from psafe.node.app import Components
from psafe.node.pipeline import (
    ActivityGate,
    DecisionBoard,
    RunResult,
    expire_decision,
    expired_confirm,
    notify_frame,
    open_all,
    poll_outputs,
    process_frame,
    report_evidence,
    send_report,
    step_confirm,
    step_exit_tracker,
)
from psafe.node.slot import LatestSlot

log = logging.getLogger("psafe.runner")


class ThreadedRunner:
    """
    T1 capture    카메라가 주는 속도대로 source.read() -> frame_slot (최신 1장만)
    T2 worker     frame_slot.get(timeout) -> process_frame -> board   (FSM을 단독 소유, 락 불필요)
                  시간 초과 -> fsm.on_no_frame()
    T3 heartbeat  heartbeat_ms마다 board.snapshot() -> outputs + Report 송신
                  판단 또는 Y의 근거 프레임이 max_decision_age_ms보다 오래되면 -> N
    T4 link-rx    (선택) C의 Control 수신
    main          감독: 지표 기록, 스레드 생존 확인, Ctrl+C, 스트림 종료, fatal_stale_s 감시
    """

    JOIN_TIMEOUT_S = 2.0

    def __init__(self, c: Components, record: bool = False, max_seconds: float | None = None):
        if isinstance(c.clock, FakeClock):
            raise ValueError("ThreadedRunner needs a real clock (FakeClock only moves when slept on)")
        self.c = c
        self.record = record
        self.max_seconds = max_seconds
        rc = c.cfg.runner
        self.period_s = rc.heartbeat_ms / 1000.0
        self.metrics_interval_s = rc.metrics_interval_s
        self.max_decision_age_s = rc.max_decision_age_ms / 1000.0
        self.fatal_stale_s = rc.fatal_stale_s
        self.frame_timeout_s = c.cfg.fsm.max_frame_age_ms / 1000.0

        self.frame_slot: LatestSlot[FramePacket] = LatestSlot()
        self.board = DecisionBoard()
        self.gate = ActivityGate()
        self.result = RunResult()
        self._stop = threading.Event()
        self._source_done = threading.Event()
        self._crashed: dict[str, str] = {}

    # ---- 생명주기 ---------------------------------------------------------

    def run(self) -> RunResult:
        c, r = self.c, self.result
        with ExitStack() as stack:
            r.start = open_all(c, stack)
            threads = [
                threading.Thread(target=self._guard("capture", self._capture_loop), name="capture", daemon=True),
                threading.Thread(target=self._guard("worker", self._worker_loop), name="worker", daemon=True),
                threading.Thread(target=self._guard("heartbeat", self._heartbeat_loop), name="heartbeat", daemon=True),
            ]
            if c.link is not None:
                threads.append(threading.Thread(target=self._guard("link-rx", self._link_loop), name="link-rx", daemon=True))
            for t in threads:
                t.start()
            try:
                self._supervise(threads)
            except KeyboardInterrupt:
                log.info("interrupted")
            finally:
                self._stop.set()
                self.frame_slot.close()
                for t in threads:
                    t.join(self.JOIN_TIMEOUT_S)
                    if t.is_alive():
                        log.warning("thread %s did not stop (blocked in a call?); abandoning it", t.name)
                final = unsafe(State.FAULT, "shutdown", c.clock.now())
                self._send_all(final)
                snap = self.board.snapshot()
                send_report(c, final, expired_confirm(snap.confirm))

        r.skipped = getattr(c.source, "skipped", 0)
        r.dropped = self.frame_slot.dropped
        log.info(
            "threaded run done: %d frames, %d dropped, %d timeouts, %d heartbeats (%d stale), avg infer %.1f ms%s",
            r.frames, r.dropped, r.timeouts, r.heartbeats, r.stale_heartbeats, r.avg_infer_ms,
            f", error: {r.error}" if r.error else "",
        )
        return r

    def stop(self) -> None:
        """실행 종료를 요청한다 (다른 스레드에서, 예: 테스트나 시그널 핸들러)."""
        self._stop.set()

    def _guard(self, name: str, fn: Callable[[], None]) -> Callable[[], None]:
        def wrapped() -> None:
            try:
                fn()
            except Exception as e:
                log.exception("%s thread crashed", name)
                self._crashed[name] = f"{type(e).__name__}: {e}"
        return wrapped

    def _supervise(self, threads: list[threading.Thread]) -> None:
        c, r = self.c, self.result
        next_metrics = c.clock.now() + self.metrics_interval_s
        last = (0, 0)  # 직전 지표 기록 시점의 (캡처한 프레임 수, 처리한 프레임 수)
        while not self._stop.is_set():
            if self._crashed:
                r.error = "; ".join(f"{k}: {v}" for k, v in self._crashed.items())
                log.error("stopping: %s", r.error)
                return
            if self._source_done.is_set():
                log.info("source ended")
                return
            dead = [t.name for t in threads if not t.is_alive()]
            if dead:
                r.error = f"thread(s) exited unexpectedly: {dead}"
                log.error("stopping: %s", r.error)
                return
            now = c.clock.now()
            if self.max_seconds is not None and now - r.start >= self.max_seconds:
                return
            if (stalled := self._stalled_for(now)) is not None:
                r.error = f"worker stalled: no new decision for {stalled:.1f} s (fatal_stale_s)"
                log.error("stopping: %s", r.error)
                return
            if now >= next_metrics:
                last = self._log_metrics(last, now - next_metrics + self.metrics_interval_s)
                next_metrics = now + self.metrics_interval_s
            if not poll_outputs(c):
                log.info("stop requested by output")
                return
            self._stop.wait(0.03)

    def _stalled_for(self, now: float) -> float | None:
        """판단 '내용'이 아니라 판단 '시각'을 본다. N이 오래 지속되는 것(카메라 고장 등)은 정상 동작이고,
        worker가 새 판단을 아예 못 내는 것만 멈춤이다."""
        if self.fatal_stale_s is None:
            return None
        d = self.board.latest()
        since = d.decided_at if d is not None else self.result.start
        age = now - since
        return age if age > self.fatal_stale_s else None

    def _log_metrics(self, last: tuple[int, int], interval: float) -> tuple[int, int]:
        cap, proc = self.frame_slot.put_count, self.result.frames
        d = self.board.latest()
        rg = self.c.health.take_ranges()
        fmt = lambda k, p: f"{rg[k][0]:.{p}f}..{rg[k][1]:.{p}f}" if k in rg else "-"  # noqa: E731
        log.info(
            "fps capture %.1f / model %.1f | dropped %d | avg infer %.1f ms | "
            "bright %s contrast %s diff %s | %s %s",
            (cap - last[0]) / interval, (proc - last[1]) / interval, self.frame_slot.dropped,
            self.result.avg_infer_ms, fmt("brightness", 0), fmt("contrast", 1), fmt("diff", 2),
            d.yn if d else "-", d.state.value if d else "-",
        )
        return cap, proc

    # ---- 스레드 -----------------------------------------------------------

    def _capture_loop(self) -> None:
        while not self._stop.is_set():
            pkt = self.c.source.read()
            if pkt is None:
                self._source_done.set()
                return
            self.frame_slot.put(pkt)

    def _worker_loop(self) -> None:
        c, r = self.c, self.result
        while not self._stop.is_set():
            pkt = self.frame_slot.get(timeout=self.frame_timeout_s)
            if self._stop.is_set():
                return
            if not self.gate.check(c):
                # 휴면 (C 대기 화면): 추론하지 않는다. 프레임은 슬롯에서 버려진다
                decision = self.gate.rest_decision(c)
                self.board.publish(decision, step_confirm(c, decision), step_exit_tracker(c, None))
            elif pkt is None:
                decision = c.fsm.on_no_frame(c.clock.now())
                self.board.publish(decision, step_confirm(c, decision), step_exit_tracker(c, None))
                r.timeouts += 1
            else:
                decision, dets = process_frame(c, pkt)
                confirm = step_confirm(c, decision)
                self.board.publish(decision, confirm, step_exit_tracker(c, dets))
                report_evidence(c, pkt, dets, confirm)      # 보고(publish) 뒤: 판정을 늦추지 않는다
                r.frames += 1
                r.infer_ms_total += dets.infer_ms if dets else 0.0
                notify_frame(c, pkt, dets, decision)
            if self.record:
                r.decisions.append(decision)

    def _heartbeat_loop(self) -> None:
        c, r = self.c, self.result
        next_t = c.clock.now()
        while not self._stop.is_set():
            now = c.clock.now()
            snap = self.board.snapshot()
            d, confirm, exit_status = snap.decision, snap.confirm, snap.exit_status
            if d is None:
                d = unsafe(State.INIT, "no_decision_yet", now)
                exit_status = None if exit_status is None else replace(exit_status, car_present=None)
            elif (stale := expire_decision(d, now, self.max_decision_age_s)) is not None:
                d, confirm = stale, expired_confirm(confirm)
                exit_status = None if exit_status is None else replace(exit_status, car_present=None)
                r.stale_heartbeats += 1
            self._send_all(d)
            send_report(c, d, confirm, exit_status=exit_status)
            r.heartbeats += 1

            next_t += self.period_s
            delay = next_t - c.clock.now()
            if delay < 0:          # 밀렸으면 (예: 느린 Output) 따라잡으려고 몰아서 보내지 않는다
                next_t, delay = c.clock.now(), 0.0
            self._stop.wait(delay)

    def _link_loop(self) -> None:
        link = self.c.link
        assert link is not None
        while not self._stop.is_set():
            link.poll(0.05)

    def _send_all(self, d: Decision) -> None:
        for o in self.c.outputs:
            try:
                o.send(d)
            except Exception:
                # 고장 난 Output 하나 때문에 나머지가 멈추면 안 된다.
                log.exception("output %s failed", type(o).__name__)
