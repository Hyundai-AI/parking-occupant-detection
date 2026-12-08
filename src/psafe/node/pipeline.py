"""카메라 Pi 실행 공용 파이프라인 단계 (SyncRunner · ThreadedRunner 공유).

프레임 처리(process_frame), 판단 만료(expire_decision), 재확인·출구 추적·링크 보고,
부품 생명주기(open_all) 및 스레드 간 최신 판단 공유판(DecisionBoard)을 둔다.
"""

from __future__ import annotations

import logging
import threading
from contextlib import ExitStack
from dataclasses import dataclass, field

from psafe.common.packets import Decision, FrameDetections, FramePacket, State, unsafe
from psafe.node.app import Components
from psafe.node.confirm import NO_CONFIRM, ConfirmStatus
from psafe.node.exit_tracker import ExitStatus

log = logging.getLogger("psafe.runner")


def process_frame(c: Components, pkt: FramePacket) -> tuple[Decision, FrameDetections | None]:
    """프레임 1장에 대해 health 검사 -> 검출기 -> FSM. 모든 Runner가 공유한다.

    검출기 예외가 루프를 죽이거나 마지막 Y를 그대로 남겨 두어서는 안 된다.
    예외는 FAULT 판단으로 바뀐다.
    """
    fault = c.health.check(pkt)
    if fault:
        # 카메라가 이상하면 모델 결과와 상관없이 N이다. 추론(RPi 100~250 ms)을 기다리지
        # 않고 바로 N을 낸다. 빈 검출 결과로 step()을 거쳐 FSM의 프레임 순서·간격
        # 기록은 계속 이어지게 한다.
        empty = FrameDetections(pkt.seq, pkt.timestamp, (), "skipped", 0.0)
        return c.fsm.step(empty, c.clock.now(), fault), None
    try:
        dets = c.detector.predict(pkt)
    except Exception:
        log.exception("detector failed on seq %d", pkt.seq)
        return c.fsm.fault("detector_error", c.clock.now()), None
    return c.fsm.step(dets, c.clock.now(), fault), dets


STANDBY_REASON = "standby"


class ActivityGate:
    """C의 휴면·기동 지시(Control.active)를 worker 루프에 적용한다 (프로토콜 v4).

    휴면 중: 프레임은 계속 받아 버리지만(카메라는 켜 둠) 검출기를 돌리지 않고, INIT/standby(N)를 낸다.
    깨어날 때: FSM·카메라 상태 검사를 처음부터 다시 시작한다 (쉬는 동안 본 것이 없으므로).
    모델은 부팅 때 올려 둔 그대로다: 깨어난 뒤 첫 프레임부터 바로 추론한다.
    링크가 없거나 C가 무응답이면 늘 깨어 있다. link.rest_on_standby=false(RGB 하차 계수)면 대기 중에도 늘 깨어 있다."""

    def __init__(self) -> None:
        self.awake = True
        self.rested = 0            # 휴면으로 건너뛴 worker 회차

    def check(self, c: Components) -> bool:
        awake = c.link is None or not c.cfg.link.rest_on_standby or c.link.active(c.clock.now())
        if awake and not self.awake:
            c.fsm.reset()
            c.health.reset()
            c.detector.reset()             # window_band: 이번 회차의 창문을 다시 찾는다
            log.info("woke up (C: active) -> detection restarts from INIT")
        elif not awake and self.awake:
            log.info("resting (C: standby) -> inference paused")
        self.awake = awake
        if not awake:
            self.rested += 1
        return awake

    @staticmethod
    def rest_decision(c: Components) -> Decision:
        return unsafe(State.INIT, STANDBY_REASON, c.clock.now())


def expire_decision(d: Decision, now: float, max_age_s: float) -> Decision | None:
    """하트비트가 보내려는 판단이 만료됐으면 N 판단을, 아니면 None을 반환한다.

    두 가지 나이를 본다.
      * 판단을 만든 시각 (decided_at): worker가 멈췄는지
      * Y의 근거 프레임을 찍은 시각 (timestamp): Y는 근거 영상보다 오래 살아남으면 안 된다.
    """
    if now - d.decided_at > max_age_s or (d.safe and now - d.timestamp > max_age_s):
        return unsafe(State.FAULT, "decision_stale", now)
    return None


def step_confirm(c: Components, d: Decision) -> ConfirmStatus:
    """worker가 판단을 낼 때마다: C의 현재 확인 요청에 이 판단을 반영한다. 링크가 없으면 NO_CONFIRM."""
    if c.link is None or c.confirm is None:
        return NO_CONFIRM
    return c.confirm.step(c.link.request(c.clock.now()), d)


def step_exit_tracker(c: Components, dets: FrameDetections | None) -> ExitStatus | None:
    """RGB 노드의 차량 존재·출구 양방향 누적기 갱신. 설정되지 않았으면 None."""
    if c.exit_tracker is None:
        return None
    return c.exit_tracker.step(dets)


def send_report(
    c: Components,
    d: Decision,
    confirm: ConfirmStatus,
    exit_status: ExitStatus | None = None,
) -> None:
    """하트비트마다: C에게 Report를 보낸다. 실패해도 다른 출력을 막지 않는다(C는 무응답으로 판정)."""
    if c.link is None:
        return
    try:
        c.link.send_report(d, confirm, c.clock.now(), exit_status=exit_status)
    except Exception:
        log.exception("link report failed")


def expired_confirm(confirm: ConfirmStatus) -> ConfirmStatus:
    """하트비트가 판단을 N으로 바꿔 보낼 때, 확인 결과도 '실패'로 바꾼다.
    (worker가 멈춘 동안 '비었음'을 계속 echo하면 안 된다.)"""
    return confirm if confirm.confirm_id is None else ConfirmStatus(confirm.confirm_id, "fault")


def report_evidence(c: Components, pkt: FramePacket, dets: FrameDetections | None, confirm: ConfirmStatus) -> None:
    """worker가 프레임을 처리한 뒤: 검사 답이 'occupied'면 감지 박스 사진을 업로드 큐에 넣는다 (node/evidence.py).
    실패해도 판정에는 영향이 없다 (E12)."""
    if c.evidence is None:
        return
    try:
        c.evidence.on_frame(pkt, dets, confirm)
    except Exception:
        log.exception("evidence capture failed")


def notify_frame(c: Components, pkt: FramePacket, dets: FrameDetections | None, decision: Decision) -> None:
    for o in c.outputs:
        try:
            o.on_frame(pkt, dets, decision)
        except Exception:
            log.exception("output %s.on_frame failed", type(o).__name__)


def poll_outputs(c: Components) -> bool:
    """메인 스레드 GUI 훅. 어떤 Output이든 종료를 요청하면 False."""
    keep = True
    for o in c.outputs:
        try:
            keep = o.poll() and keep
        except Exception:
            log.exception("output %s.poll failed", type(o).__name__)
    return keep


def open_all(c: Components, stack: ExitStack) -> float:
    """Output -> Link -> 검출기 -> Source 순으로 연다 (카메라를 마지막에 열어 모델 로딩 시간 때문에
    첫 프레임이 오래된 프레임이 되지 않게 한다). Source 안정화(settle_s) 직후 시각을 반환한다."""
    for o in c.outputs:
        o.open()
        stack.callback(o.close)
    if c.link is not None:
        c.link.open()
        stack.callback(c.link.close)
    if c.evidence is not None:
        c.evidence.open()
        stack.callback(c.evidence.close)
    c.detector.load()
    stack.callback(c.detector.close)
    c.detector.warmup()
    c.source.open()
    stack.callback(c.source.close)
    return c.clock.now()


@dataclass
class RunResult:
    start: float = 0.0                 # Source를 연 시각
    decisions: list[Decision] = field(default_factory=list)
    confirms: list[ConfirmStatus] = field(default_factory=list)   # decisions와 같은 순서 (링크가 없으면 NO_CONFIRM)
    frames: int = 0                    # 모델이 처리한 프레임 수
    timeouts: int = 0                  # 프레임 없이 끝난 대기 횟수
    skipped: int = 0                   # 처리가 느려서 Source가 건너뛴 프레임 수
    dropped: int = 0                   # worker가 가져가기 전에 슬롯에서 덮어쓰인 프레임 수
    heartbeats: int = 0
    stale_heartbeats: int = 0          # 판단이 너무 오래되어 N을 보낸 하트비트 수
    infer_ms_total: float = 0.0
    error: str | None = None           # 무언가 고장 나서 실행이 멈췄으면 설정됨

    @property
    def avg_infer_ms(self) -> float:
        return self.infer_ms_total / self.frames if self.frames else 0.0


@dataclass(frozen=True, slots=True)
class BoardSnapshot:
    """DecisionBoard의 스레드 안전한 일괄 스냅샷."""
    decision: Decision | None
    confirm: ConfirmStatus
    exit_status: ExitStatus | None = None


class DecisionBoard:
    """최신 판단 공유판. worker가 쓰고 heartbeat가 읽는다.
    (LatestSlot이 아닌 이유: FAULT 판단은 seq가 -1이고, heartbeat는 같은 판단을 매 주기 다시 읽어야 한다.)"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snap = BoardSnapshot(None, NO_CONFIRM, None)

    def publish(
        self,
        d: Decision,
        confirm: ConfirmStatus = NO_CONFIRM,
        exit_status: ExitStatus | None = None,
    ) -> None:
        """판단과 그 시점의 확인 상태·출구 추적 상태를 한 묶음으로 게시한다."""
        with self._lock:
            self._snap = BoardSnapshot(d, confirm, exit_status)

    def latest(self) -> Decision | None:
        with self._lock:
            return self._snap.decision

    def snapshot(self) -> BoardSnapshot:
        with self._lock:
            return self._snap
