"""SyncRunner: 단일 루프 결정적 실행기 (FakeClock + 시나리오 테스트용)."""

from __future__ import annotations

import logging
from contextlib import ExitStack

from psafe.common.packets import Decision, State, unsafe
from psafe.node.app import Components
from psafe.node.confirm import ConfirmStatus
from psafe.node.exit_tracker import ExitStatus
from psafe.node.pipeline import (
    ActivityGate,
    RunResult,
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

log = logging.getLogger("psafe.runner")


class SyncRunner:
    """source.read -> process_frame -> outputs.send 를 한 프레임씩 수행한다.

    프레임이 끊겼을 때 threaded worker가 하는 동작도 재현한다: 프레임 없이
    `frame timeout`이 지날 때마다 fsm.on_no_frame()을 호출한다.
    """

    def __init__(self, c: Components, max_frames: int | None = None):
        self.c = c
        self.max_frames = max_frames
        self.frame_timeout_s = c.cfg.fsm.max_frame_age_ms / 1000.0
        self.gate = ActivityGate()

    def run(self) -> RunResult:
        c, result = self.c, RunResult()
        with ExitStack() as stack:
            result.start = last_t = open_all(c, stack)

            while self.max_frames is None or result.frames < self.max_frames:
                pkt = c.source.read()
                if pkt is None:
                    break
                if c.link is not None:
                    while c.link.poll(0):         # 지금까지 도착한 Control을 모두 반영
                        pass
                if not self.gate.check(c):        # 휴면 (C 대기 화면): 추론 없이 INIT/standby
                    self._emit(self.gate.rest_decision(c), result, exit_status=step_exit_tracker(c, None))
                    last_t = c.clock.now()
                    continue
                # 직전 프레임/판단 이후 간격이 크면 -> worker라면 시간 초과가 났을 것.
                while pkt.timestamp - last_t > self.frame_timeout_s:
                    last_t += self.frame_timeout_s
                    self._emit(c.fsm.on_no_frame(last_t), result, exit_status=step_exit_tracker(c, None))
                    result.timeouts += 1

                decision, dets = process_frame(c, pkt)
                exit_status = step_exit_tracker(c, dets)
                last_t = decision.decided_at
                confirm = self._emit(decision, result, exit_status=exit_status)
                report_evidence(c, pkt, dets, confirm)
                notify_frame(c, pkt, dets, decision)
                result.frames += 1
                result.infer_ms_total += dets.infer_ms if dets else 0.0
                if not poll_outputs(c):
                    log.info("stop requested by output")
                    break

            self._emit(unsafe(State.FAULT, "shutdown", c.clock.now()), result, record=False, final=True)

        result.skipped = getattr(c.source, "skipped", 0)
        log.info(
            "sync run done: %d frames, %d skipped, %d timeouts, avg infer %.2f ms",
            result.frames, result.skipped, result.timeouts, result.avg_infer_ms,
        )
        return result

    def _emit(
        self,
        decision: Decision,
        result: RunResult,
        record: bool = True,
        final: bool = False,
        exit_status: ExitStatus | None = None,
    ) -> ConfirmStatus:
        # Sync 모드에서는 판단 1개 = worker 1회 = 하트비트 1회로 본다.
        confirm = expired_confirm(self.c.confirm.status) if final and self.c.confirm else step_confirm(self.c, decision)
        for o in self.c.outputs:
            o.send(decision)
        send_report(self.c, decision, confirm, exit_status=exit_status)
        if record:
            result.decisions.append(decision)
            result.confirms.append(confirm)
        return confirm
