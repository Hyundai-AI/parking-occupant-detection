"""터치 위저드 (docs/SCENARIOS.md). 순수 로직: 입출력 없음, 시각은 인자로 받는다.

시작과 끝은 이용자가 D 화면에서 선언하고, C는 그 순간 한 번만 검사한다.

    STANDBY ──start(화면 터치)──► Q1 ──q1_yes──► DETECTING ──모든 노드 empty──► PASS_Q2 ──q2_yes──► PERMIT
       ▲                          │                ├──한 대라도 occupied──► WARN_OCCUPIED ──recheck──► DETECTING
       │                          │                └──fault·무응답·시간 초과──► WARN_UNKNOWN ──recheck──► DETECTING
       │                          │                   (최초 포함 연속 실패가 max_retries가 되면 CALL_ADMIN)
       │                          └── q1_no: Q1에 머무름 (무조작 시간만 다시 셈)
       └── permit_hold_s · q2_no · input_timeout(Q1·PASS_Q2) · cancel(WARN_*) · admin_reset(CALL_ADMIN)

    start_screen=False면 STANDBY를 쓰지 않는다: Q1이 시작·복귀 지점이고 Q1에는 시간 초과가 없다 (예전 동작).

연속 감지 안내: 실패가 window_hint_after회 이상인 WARN_OCCUPIED는 window_hint=True로 낸다
(출력 FSM이 "유리창을 내리고 다시 검사" 문구로 바꾼다). CALL_ADMIN(retries_exhausted)은 유리창 + 관리자 안내.

두 부분으로 나뉜다.
    Inspection  검사 1회. 현재 confirm_id에 대한 노드의 답(Report.confirm)만 본다 (SCENARIOS I3).
                노드의 평소 상태(Report.state, count)는 쓰지 않는다: Q1 직전 프레임의 잔상 방지.
                받은 답은 노드별로 기억한다: 통신이 잠깐 끊겨도 이미 받은 답을 잃지 않는다.
    WizardFSM   화면 흐름. 검사 결과를 받으면 그 단계에 고정한다 (I6): 이후 통신이 흔들려도
                화면은 이용자 입력이나 시간 제한으로만 바뀐다.
"""

import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum

from psafe.common.messages import MAX_SEQ, Report
from psafe.common.peer import Received
from psafe.common.verdict import Verdict, VerdictKind, WizardInfo, WizardStep
from psafe.hub.aggregator import MAX_EVIDENCE_AGE_MS, evidence_age_ms
from psafe.hub.config import WizardConfig

_FINAL = ("empty", "occupied", "fault")


@dataclass(frozen=True, slots=True)
class InspectionOutcome:
    kind: VerdictKind                  # EMPTY / OCCUPIED / UNKNOWN
    reason: str                        # confirmed / person_<node> / confirm_fault_<node> / confirm_timeout
    occupied_nodes: tuple[str, ...] = ()
    unknown_nodes: tuple[str, ...] = ()


class Inspection:
    """confirm_id 하나에 대한 검사 1회.

    결과 (위가 먼저, I5):
        OCCUPIED  한 노드라도 'occupied' -> 즉시 확정
        UNKNOWN   모든 노드가 답했는데 'fault'가 있음, 또는 timeout_s 안에 답하지 않은 노드가 있음
        EMPTY     모든 노드가 'empty' (I4)
    'fault'만으로는 바로 확정하지 않는다: 다른 노드가 'occupied'라고 답할 수 있어서다.

    'empty'는 받는 순간 근거 나이가 max_evidence_age_ms 이하일 때만 받는다 (나이를 모르면 받지 않음).
    통신에 묵었다 도착한 답으로 통과시키지 않기 위해서다. 노드는 200 ms마다 다시 보고하므로 다음 보고를
    기다리면 된다. 한 번 받은 답은 나중에 나이로 다시 무효로 만들지 않는다 (통신이 흔들릴 때마다 결과가
    흔들리던 P4로 돌아가지 않기 위해서). 'occupied'·'fault'는 안전한 쪽이라 나이와 관계없이 받는다.
    """

    def __init__(
        self,
        nodes: Sequence[str],
        confirm_id: int,
        started: float,
        timeout_s: float,
        max_evidence_age_ms: float = MAX_EVIDENCE_AGE_MS,
    ):
        self.nodes = tuple(nodes)
        self.confirm_id = confirm_id
        self.started = started
        self.timeout_s = timeout_s
        self.max_evidence_age_ms = max_evidence_age_ms
        self.answers: dict[str, str] = {}

    def step(self, latest: Mapping[str, Received[Report] | None], now: float) -> InspectionOutcome | None:
        for n in self.nodes:
            rec = latest.get(n)
            if rec is None or rec.msg.confirm_id != self.confirm_id or rec.msg.confirm not in _FINAL:
                continue                                   # 'pending'은 이미 받은 답을 지우지 않는다
            if rec.msg.confirm == "empty":
                age = evidence_age_ms(rec, now)
                if age is None or age > self.max_evidence_age_ms:
                    continue
            self.answers[n] = rec.msg.confirm

        occupied = tuple(n for n in self.nodes if self.answers.get(n) == "occupied")
        faults = tuple(n for n in self.nodes if self.answers.get(n) == "fault")
        missing = tuple(n for n in self.nodes if n not in self.answers)
        if occupied:
            return InspectionOutcome(VerdictKind.OCCUPIED, f"person_{occupied[0]}", occupied, faults)
        if not missing:
            if faults:
                return InspectionOutcome(VerdictKind.UNKNOWN, f"confirm_fault_{faults[0]}", (), faults)
            return InspectionOutcome(VerdictKind.EMPTY, "confirmed")
        if now - self.started > self.timeout_s:
            reason = f"confirm_fault_{faults[0]}" if faults else "confirm_timeout"
            return InspectionOutcome(VerdictKind.UNKNOWN, reason, (), faults + missing)
        return None


class WizardAction(str, Enum):
    START = "start"
    Q1_YES = "q1_yes"
    Q1_NO = "q1_no"
    RECHECK = "recheck"
    Q2_YES = "q2_yes"
    Q2_NO = "q2_no"
    CANCEL = "cancel"
    SOS = "sos"
    ADMIN_RESET = "admin_reset"


_S, _A = WizardStep, WizardAction
_ALLOWED: dict[WizardStep, frozenset[WizardAction]] = {
    _S.STANDBY: frozenset({_A.START, _A.SOS}),
    _S.Q1: frozenset({_A.Q1_YES, _A.Q1_NO, _A.SOS}),
    _S.DETECTING: frozenset({_A.SOS}),
    _S.PASS_Q2: frozenset({_A.Q2_YES, _A.Q2_NO, _A.SOS}),
    _S.PERMIT: frozenset({_A.SOS}),
    _S.WARN_OCCUPIED: frozenset({_A.RECHECK, _A.CANCEL, _A.SOS}),
    _S.WARN_UNKNOWN: frozenset({_A.RECHECK, _A.CANCEL, _A.SOS}),
    _S.CALL_ADMIN: frozenset({_A.ADMIN_RESET, _A.SOS}),     # SOS는 이미 관리자 확인 상태라 받기만 한다
}


# 단계별 화면 버튼 (그리는 순서). 화면은 이 목록만 그린다 (판정 규칙을 화면에 두지 않는다)
_BUTTONS: dict[WizardStep, tuple[WizardAction, ...]] = {
    _S.STANDBY: (_A.START,),                     # 화면은 이 버튼 말고 빈 곳을 눌러도 start를 보낸다
    _S.Q1: (_A.Q1_YES, _A.Q1_NO),
    _S.DETECTING: (),
    _S.PASS_Q2: (_A.Q2_YES, _A.Q2_NO),
    _S.PERMIT: (),
    _S.WARN_OCCUPIED: (_A.RECHECK, _A.CANCEL),
    _S.WARN_UNKNOWN: (_A.RECHECK, _A.CANCEL),
    _S.CALL_ADMIN: (_A.ADMIN_RESET,),            # 인증 없음 (SCENARIOS E13 보류)
}
assert all(set(b) <= _ALLOWED[s] for s, b in _BUTTONS.items())

_HOME_REASON = {_S.STANDBY: "standby", _S.Q1: "q1"}


class WizardFSM:
    def __init__(
        self,
        nodes: Sequence[str],
        cfg: WizardConfig,
        confirm_timeout_s: float,
        max_evidence_age_ms: float = MAX_EVIDENCE_AGE_MS,
        first_confirm_id: int | None = None,
    ):
        if not nodes or len(set(nodes)) != len(nodes):
            raise ValueError(f"nodes must be non-empty and unique, got {nodes!r}")
        self.nodes = tuple(nodes)
        self.cfg = cfg
        self.confirm_timeout_s = confirm_timeout_s
        self.max_evidence_age_ms = max_evidence_age_ms
        self._next_id = secrets.randbelow(2**31) if first_confirm_id is None else first_confirm_id
        # 시작·복귀 지점 (C가 재시작해도 여기부터: SCENARIOS E6)
        self.home = WizardStep.STANDBY if cfg.start_screen else WizardStep.Q1
        self.current = self.home
        self.token = 0
        self.failures = 0
        self._entered_at = 0.0
        self._reason = _HOME_REASON[self.home]
        self._inspection: Inspection | None = None
        self._outcome: InspectionOutcome | None = None

    @property
    def confirm_id(self) -> int | None:
        """노드에게 보낼 confirm_id. DETECTING 동안만 있다."""
        return self._inspection.confirm_id if self._inspection is not None else None

    # ---- 이용자 입력 --------------------------------------------------------

    def handle(self, action: WizardAction | str, token: int | None, now: float) -> bool:
        """버튼 입력 1개. 받아들였으면 True.
        token이 지금 값과 다르면(이미 화면이 바뀐 뒤의 입력) 무시한다. None이면 확인하지 않는다 (관리 도구용)."""
        try:
            action = WizardAction(action)
        except ValueError:
            return False
        if token is not None and (type(token) is not int or token != self.token):   # JSON false == 0 방지
            return False
        if action not in _ALLOWED[self.current]:
            return False

        if action == _A.SOS:
            if self.current != _S.CALL_ADMIN:                     # 이미 CALL_ADMIN이면 그대로 (화면에 "받음")
                self._go(_S.CALL_ADMIN, now, "sos")                 # SOS는 허가를 풀지 않는다 (I8, DEC-008)
        elif action == _A.START:
            self._go(_S.Q1, now, "q1")
        elif action == _A.Q1_NO:
            self._entered_at = now                                # Q1에 머무름 (M6). 무조작 시간만 다시 센다
        elif action in (_A.Q1_YES, _A.RECHECK):
            self._start_inspection(now)
        elif action == _A.Q2_YES:
            self._go(_S.PERMIT, now, "permit")
        elif action in (_A.Q2_NO, _A.CANCEL, _A.ADMIN_RESET):
            self._reset(now)
        return True

    # ---- 하트비트 -----------------------------------------------------------

    def step(self, live: Verdict, latest: Mapping[str, Received[Report] | None], now: float) -> Verdict:
        """하트비트 1회. live는 auto_confirm=False Aggregator의 실시간 판정 (노드별 상태 표시용)."""
        if self.current == _S.DETECTING and self._inspection is not None:
            outcome = self._inspection.step(latest, now)
            if outcome is not None:
                self._finish_inspection(outcome, now)
        elif self.current == _S.PASS_Q2 and now - self._entered_at >= self.cfg.input_timeout_s:
            self._reset(now)                                      # M7
        elif (self.current == _S.Q1 and self.home == _S.STANDBY
              and now - self._entered_at >= self.cfg.input_timeout_s):
            self._reset(now)                                      # 화면만 눌러 두고 떠난 경우 -> 대기 화면
        elif self.current == _S.PERMIT and now - self._entered_at >= self.cfg.permit_hold_s:
            self._reset(now)
        return self._compose(live, now)

    # ---- 내부 함수 ---------------------------------------------------------

    def _start_inspection(self, now: float) -> None:
        cid = self._next_id
        self._next_id = (self._next_id + 1) % (MAX_SEQ + 1)
        self._inspection = Inspection(self.nodes, cid, now, self.confirm_timeout_s, self.max_evidence_age_ms)
        self._outcome = None
        self._go(_S.DETECTING, now, "inspecting")

    def _finish_inspection(self, outcome: InspectionOutcome, now: float) -> None:
        self._inspection = None
        self._outcome = outcome
        if outcome.kind == VerdictKind.EMPTY:
            self.failures = 0
            self._go(_S.PASS_Q2, now, "confirmed")
            return
        self.failures += 1
        if self.failures >= self.cfg.max_retries:
            self._go(_S.CALL_ADMIN, now, "retries_exhausted")       # M4
        elif outcome.kind == VerdictKind.OCCUPIED:
            self._go(_S.WARN_OCCUPIED, now, outcome.reason)
        else:
            self._go(_S.WARN_UNKNOWN, now, outcome.reason)

    def _reset(self, now: float) -> None:
        self.failures = 0
        self._inspection = None
        self._outcome = None
        self._go(self.home, now, _HOME_REASON[self.home])

    def _go(self, step: WizardStep, now: float, reason: str) -> None:
        if step != _S.DETECTING:
            self._inspection = None
        self.current = step
        self.token += 1
        self._entered_at = now
        self._reason = reason

    def _compose(self, live: Verdict, now: float) -> Verdict:
        step, out = self.current, self._outcome
        if step in (_S.STANDBY, _S.Q1, _S.DETECTING):
            kind, reason = VerdictKind.CHECKING, self._reason
        elif step in (_S.PASS_Q2, _S.PERMIT):
            kind, reason = VerdictKind.EMPTY, "confirmed"
        elif step == _S.CALL_ADMIN:
            # 감지로 끝났으면 OCCUPIED를 유지해 관리자가 가장 확실한 정보를 본다. 그 밖(SOS 등)은 UNKNOWN
            kind = VerdictKind.OCCUPIED if out is not None and out.kind == VerdictKind.OCCUPIED else VerdictKind.UNKNOWN
            reason = self._reason
        else:                                                     # WARN_*: 검사 결과에 고정 (I6)
            assert out is not None
            kind, reason = out.kind, out.reason
        show_nodes = step in (_S.WARN_OCCUPIED, _S.WARN_UNKNOWN, _S.CALL_ADMIN) and out is not None
        info = WizardInfo(
            step=step,
            token=self.token,
            permit=step == _S.PERMIT,                              # I1
            failures=self.failures,
            max_retries=self.cfg.max_retries,
            reason=self._reason,
            occupied_nodes=out.occupied_nodes if show_nodes else (),
            unknown_nodes=out.unknown_nodes if show_nodes else (),
            actions=tuple(a.value for a in _BUTTONS[step]),
            window_hint=step == _S.WARN_OCCUPIED and self.failures >= self.cfg.window_hint_after,
        )
        return Verdict(kind, reason, live.nodes, self.confirm_id, now, wizard=info)
