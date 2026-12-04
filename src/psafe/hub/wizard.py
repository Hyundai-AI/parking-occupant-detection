"""터치 위저드 (docs/SCENARIOS.md). 순수 로직: 입출력 없음, 시각은 인자로 받는다.

시작과 끝은 이용자가 D 화면에서 선언하고, C는 그 순간 한 번만 검사한다.

    STANDBY(대기, LED 끔, 노드 휴면) ──start(화면 터치)──► Q1 "사람이 모두 내렸습니까?" (노랑, 노드 기동)
      Q1 ──q1_no──► STAY "사람이 있으면 이용할 수 없습니다" ──home──► STANDBY
      Q1 ──q1_yes──► DETECTING (검사 1회)
            ├─ 모든 노드 empty ──► PASS_Q2 "사람이 감지되지 않았습니다 / 주차하시겠습니까?" (초록)
            │     ├─ q2_yes ──► PERMIT: 빈 공간 탐색 → {zone} 구역으로 진행 → {zone} 주차 완료 (parking_step_s 간격) ──► STANDBY
            │     └─ q2_no  ──► Q3 "정말 주차를 취소하시겠습니까?"
            │                     ├─ q3_yes ──► CANCELLED "주차를 취소하였습니다" (notice_s) ──► STANDBY
            │                     └─ q3_no  ──► Q1 (처음부터 다시 확인)
            ├─ 한 대라도 occupied ──► WARN_OCCUPIED "사람이 감지되었습니다" + "사람이 모두 내렸습니까?"
            └─ fault·무응답·시간 초과 ──► WARN_UNKNOWN "확인할 수 없습니다"   + "사람이 모두 내렸습니까?"
                  WARN_* ──recheck(예)──► DETECTING     WARN_* ──q1_no(아니오)──► STAY
                  최초 포함 연속 실패가 max_retries(3)회 ──► CALL_ADMIN "SOS 관리자 호출하시겠습니까?"
                        ├─ sos_yes ──► ADMIN_WAIT "관리자 확인 대기" ──home(시연용 처음으로)──► STANDBY
                        └─ home ────► STANDBY
    화면의 SOS 버튼(sos)은 어느 단계에서든 ADMIN_WAIT로 간다. admin_reset(관리 도구, 버튼 없음)은 어디서든 STANDBY로.
    무조작 시간 초과(input_timeout_s): Q1 · STAY · PASS_Q2 · Q3 -> STANDBY. 경고·관리자 단계에는 시간 초과가 없다.

    미완료 세션 잠금 (lock_unclosed, 기본 꺼짐. docs/V2_FINAL_DESIGN.md §4): start부터 잠근다. 잠금 중에는
      무조작 시간 초과 ──► ADMIN_WAIT(unclosed_loop)      STAY의 home ──► Q1 (처음부터 다시 확인)
      CALL_ADMIN은 sos_yes만 (home은 화면에서 숨기고 handle()에서도 거부)
      ADMIN_WAIT의 home(처음으로, 시연용)은 그대로 둔다 -> 잠금을 풀고 STANDBY (현장 시험에서 화면으로 해제)
    잠금을 푸는 길: 주차 안내 완료 · 취소 안내 완료 · ADMIN_WAIT의 처음으로 · admin_reset (모두 _reset).

    start_screen=False면 STANDBY를 쓰지 않는다: Q1이 시작·복귀 지점이고 Q1에는 시간 초과가 없다.

노드 기동 (nodes_active): STANDBY에서는 False, 그 밖의 단계에서는 True. C가 Control로 매 주기 보내고,
노드는 False 동안 추론을 쉰다 (모델은 메모리에 올려 둔 채). start로 깨어나 Q1을 읽는 동안 준비된다.

두 부분으로 나뉜다.
    Inspection  검사 1회. 현재 confirm_id에 대한 노드의 답(Report.confirm)만 본다 (SCENARIOS I3).
                노드의 평소 상태(Report.state, count)는 쓰지 않는다: Q1 직전 프레임의 잔상 방지.
                받은 답은 노드별로 기억한다: 통신이 잠깐 끊겨도 이미 받은 답을 잃지 않는다.
                단 'empty'는 그 노드가 계속 살아 있고(같은 boot) 지금도 'empty'라고 말할 때만 유효하다 (E2·E4).
    WizardFSM   화면 흐름. 검사 결과를 받으면 그 단계에 고정한다 (I6): 이후 통신이 흔들려도
                화면은 이용자 입력이나 시간 제한으로만 바뀐다.
"""

import secrets
from collections.abc import Callable, Mapping, Sequence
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

    저장한 'empty'는 매 틱 다시 확인해 아래 중 하나면 버린다 (그 노드는 새로 답할 때까지 '답 없음'):
        * 그 노드가 무응답 (latest가 None = node_timeout_ms 넘게 보고 없음. 그보다 짧은 끊김은 영향 없음)
        * boot가 바뀜 (재부팅: 끊긴 동안 본 것을 알 수 없다)
        * 같은 confirm_id에 대한 지금 답이 'empty'가 아님 (재부팅·C 무응답 뒤 'pending'으로 되돌아감)
    끊긴 동안 사람이 보였어도 C는 알 수 없으므로, 예전 'empty'를 통과 근거로 쓰지 않는다.
    저장한 'fault'는 같은 검사 안에서 'empty'로 바뀌지 않는다 ('occupied'로만 바뀐다). 장애를 낸 노드가
    재부팅·복구 뒤 'empty'를 보내도 이 검사는 확인 불가로 끝난다 (다시 검사에서 새로 확인한다).

    제한 시간(timeout_s)이 지난 뒤에는 새 'empty'를 받지 않는다. 'occupied'·'fault'는 그때도 받는다
    (막는 쪽이고, 시간 초과보다 '사람 감지'가 이용자에게 더 정확한 안내다).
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
        self._empty_boot: dict[str, str] = {}             # 'empty'를 보낸 노드의 boot (재부팅 감지용)

    def step(self, latest: Mapping[str, Received[Report] | None], now: float) -> InspectionOutcome | None:
        late = now - self.started > self.timeout_s
        for n in self.nodes:
            rec = latest.get(n)
            msg = rec.msg if rec is not None and rec.msg.confirm_id == self.confirm_id else None
            if self.answers.get(n) == "empty" and (
                    msg is None or msg.boot != self._empty_boot[n] or msg.confirm != "empty"):
                del self.answers[n]                        # 끊김·재부팅·pending 복귀: 예전 empty를 쓰지 않는다
            if msg is None or msg.confirm not in _FINAL:
                continue
            if msg.confirm == "empty":
                if self.answers.get(n) == "empty":
                    continue                               # 이미 받은 empty: 나이로 다시 무효로 만들지 않는다
                if self.answers.get(n) == "fault":
                    continue                               # 저장한 fault를 empty로 덮지 않는다 (막는 쪽 유지)
                if late:
                    continue                               # 제한 시간이 지난 뒤의 새 empty는 받지 않는다
                age = evidence_age_ms(rec, now)
                if age is None or age > self.max_evidence_age_ms:
                    continue
                self._empty_boot[n] = msg.boot
            self.answers[n] = msg.confirm

        occupied = tuple(n for n in self.nodes if self.answers.get(n) == "occupied")
        faults = tuple(n for n in self.nodes if self.answers.get(n) == "fault")
        missing = tuple(n for n in self.nodes if n not in self.answers)
        if occupied:
            return InspectionOutcome(VerdictKind.OCCUPIED, f"person_{occupied[0]}", occupied, faults)
        if not missing:
            if faults:
                return InspectionOutcome(VerdictKind.UNKNOWN, f"confirm_fault_{faults[0]}", (), faults)
            return InspectionOutcome(VerdictKind.EMPTY, "confirmed")
        if late:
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
    Q3_YES = "q3_yes"
    Q3_NO = "q3_no"
    SOS_YES = "sos_yes"
    HOME = "home"
    SOS = "sos"
    ADMIN_RESET = "admin_reset"


_S, _A = WizardStep, WizardAction
# sos(화면 위 SOS 버튼)와 admin_reset(관리 도구)은 아래 표와 별도로 거의 모든 단계에서 받는다 (handle 참고)
_ALLOWED: dict[WizardStep, frozenset[WizardAction]] = {
    _S.STANDBY: frozenset({_A.START}),
    _S.Q1: frozenset({_A.Q1_YES, _A.Q1_NO}),
    _S.STAY: frozenset({_A.HOME}),
    _S.DETECTING: frozenset(),
    _S.PASS_Q2: frozenset({_A.Q2_YES, _A.Q2_NO}),
    _S.Q3: frozenset({_A.Q3_YES, _A.Q3_NO}),
    _S.PERMIT: frozenset(),
    _S.CANCELLED: frozenset(),
    _S.WARN_OCCUPIED: frozenset({_A.RECHECK, _A.Q1_NO}),
    _S.WARN_UNKNOWN: frozenset({_A.RECHECK, _A.Q1_NO}),
    _S.CALL_ADMIN: frozenset({_A.SOS_YES, _A.HOME}),
    _S.ADMIN_WAIT: frozenset({_A.HOME}),                    # 인증 없는 시연용 복귀 (SCENARIOS E13 보류)
}

# 단계별 화면 버튼 (그리는 순서). 화면은 이 목록만 그린다 (판정 규칙을 화면에 두지 않는다)
_BUTTONS: dict[WizardStep, tuple[WizardAction, ...]] = {
    _S.STANDBY: (_A.START,),                     # 화면은 이 버튼 말고 빈 곳을 눌러도 start를 보낸다
    _S.Q1: (_A.Q1_YES, _A.Q1_NO),
    _S.STAY: (_A.HOME,),
    _S.DETECTING: (),
    _S.PASS_Q2: (_A.Q2_YES, _A.Q2_NO),
    _S.Q3: (_A.Q3_YES, _A.Q3_NO),
    _S.PERMIT: (),
    _S.CANCELLED: (),
    _S.WARN_OCCUPIED: (_A.RECHECK, _A.Q1_NO),
    _S.WARN_UNKNOWN: (_A.RECHECK, _A.Q1_NO),
    _S.CALL_ADMIN: (_A.SOS_YES, _A.HOME),
    _S.ADMIN_WAIT: (_A.HOME,),
}
assert set(_ALLOWED) == set(_BUTTONS) == set(WizardStep)
assert all(set(b) <= _ALLOWED[s] for s, b in _BUTTONS.items())

_HOME_REASON = {_S.STANDBY: "standby", _S.Q1: "q1"}
# 잠금 중에 처음으로(home)를 받지 않는 단계 (CALL_ADMIN은 sos_yes만).
# ADMIN_WAIT의 처음으로(시연용)는 원래 설계대로 둔다: 관리자 확인 화면에서 사람이 직접 풀 수 있게
_LOCKED_NO_HOME = frozenset({_S.CALL_ADMIN})
# 이용자 입력이 없으면 대기로 돌아가는 단계 (Q1은 STANDBY를 쓸 때만)
_INPUT_TIMEOUT = frozenset({_S.Q1, _S.STAY, _S.PASS_Q2, _S.Q3})
# PERMIT 안의 주차 안내 단계 (parking_step_s마다 다음으로). WizardInfo.reason으로 나간다
PARKING_PHASES = ("parking_search", "parking_go", "parking_done")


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
        if cfg.lock_unclosed and not cfg.start_screen:            # 설정 검증(hub/config.py)을 거치지 않은 경우
            raise ValueError("lock_unclosed requires start_screen (a session starts with the screen touch)")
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
        self.locked = False                                       # 미완료 세션 잠금 (lock_unclosed일 때만 켜짐)
        self._entered_at = 0.0
        self._reason = _HOME_REASON[self.home]
        self._inspection: Inspection | None = None
        self._outcome: InspectionOutcome | None = None
        self._outcome_id: int | None = None                       # _outcome을 낸 검사의 confirm_id
        # 통과 전 확인 (확장 훅, 기본 None = 그대로 통과). 모든 노드가 empty여도 이 함수가 사유를 돌려주면
        # 통과하지 않고 '확인 불가'(WARN_UNKNOWN, 그 사유)로 간다. 실패 횟수·재검사·관리자 호출은 기존 규칙 그대로.
        # 예: psafe_v3 진입 확인 (탑승 인원 미확인, 탑승 ≠ 하차). 재검사(recheck)마다 다시 묻는다
        self.pass_gate: Callable[[float], str | None] | None = None

    @property
    def confirm_id(self) -> int | None:
        """노드에게 보낼 confirm_id. DETECTING 동안만 있다."""
        return self._inspection.confirm_id if self._inspection is not None else None

    @property
    def nodes_active(self) -> bool:
        """노드가 카메라 추론을 돌려야 하는가. 대기(STANDBY) 중에만 쉰다."""
        return self.current != _S.STANDBY
    @property
    def evidence_id(self) -> int | None:
        """탐지 근거 사진을 받고 보여 줄 검사 번호 (hub/evidence.py). DETECTING이면 진행 중인 검사,
        WARN_OCCUPIED·CALL_ADMIN·ADMIN_WAIT이고 마지막 검사가 사람 감지(OCCUPIED)로 끝났으면 그 검사. 그 밖(대기·Q1·STAY,
        통과·허가·취소, 확인 불가, 통과·확인 불가 뒤 SOS, 검사 없이 SOS)은 None -> 사진을 지운다."""
        if self._inspection is not None:
            return self._inspection.confirm_id
        if (self.current in (_S.WARN_OCCUPIED, _S.CALL_ADMIN, _S.ADMIN_WAIT)
                and self._outcome is not None and self._outcome.kind == VerdictKind.OCCUPIED):
            return self._outcome_id
        return None

    # ---- 이용자 입력 --------------------------------------------------------

    def handle(self, action: WizardAction | str, token: int | None, now: float) -> bool:
        """버튼 입력 1개. 받아들였으면 True.
        token이 지금 값과 다르면(이미 화면이 바뀐 뒤의 입력) 무시한다. None이면 확인하지 않는다 (관리 도구용).
        제한 시간이 이미 지났으면 그 전이(대기 복귀 등)를 먼저 적용한다: 마감 시각에 도착한 q2_yes가
        PERMIT으로 가지 않고, 바뀐 token 때문에 무시된다 (M7)."""
        self._expire(now)
        try:
            action = WizardAction(action)
        except ValueError:
            return False
        if token is not None and (type(token) is not int or token != self.token):   # JSON false == 0 방지
            return False

        if action == _A.SOS:                                       # 화면 위 SOS: 어디서든 관리자 확인 대기로
            if self.current == _S.STANDBY:
                return False                                       # 대기 화면에는 SOS 버튼이 없다
            if self.current != _S.ADMIN_WAIT:                      # 이미 대기 중이면 그대로 (화면에 "받음")
                self._go(_S.ADMIN_WAIT, now, "sos")                  # SOS는 허가를 주지 않는다 (I8, DEC-008)
            return True
        if action == _A.ADMIN_RESET:                               # 관리 도구: 어디서든 처음으로
            if self.current == self.home:
                return False
            self._reset(now)
            return True
        if action not in _ALLOWED[self.current]:
            return False
        if action == _A.HOME and self.locked and self.current in _LOCKED_NO_HOME:
            return False                                           # 잠금 중: 버튼을 숨겨도 직접 보낸 요청까지 거부 (L2)

        if action == _A.START:
            self.locked = self.cfg.lock_unclosed                   # T1
            self._go(_S.Q1, now, "q1")
        elif action == _A.Q1_NO:
            self.failures = 0
            self._outcome = self._outcome_id = None
            self._go(_S.STAY, now, "not_ready")                   # 노드는 깨어 있는 채로 대기 (검사 요청 없음)
        elif action in (_A.Q1_YES, _A.RECHECK):
            self._start_inspection(now)
        elif action == _A.Q2_YES:
            self._go(_S.PERMIT, now, PARKING_PHASES[0])
        elif action == _A.Q2_NO:
            self._go(_S.Q3, now, "cancel_ask")
        elif action == _A.Q3_YES:
            self._go(_S.CANCELLED, now, "cancelled")
        elif action == _A.Q3_NO:
            self._go(_S.Q1, now, "q1")                             # 취소하지 않음 -> 처음부터 다시 확인
        elif action == _A.SOS_YES:
            self._go(_S.ADMIN_WAIT, now, "admin_called")
        elif action == _A.HOME:
            if self.locked and self.current == _S.STAY:            # T4: STAY의 처음으로 -> 처음부터 다시 확인
                self._go(_S.Q1, now, "q1")
            else:
                self._reset(now)                                   # ADMIN_WAIT의 처음으로는 잠금 중에도 해제 (T6)
        return True

    # ---- 하트비트 -----------------------------------------------------------

    def step(self, live: Verdict, latest: Mapping[str, Received[Report] | None], now: float) -> Verdict:
        """하트비트 1회. live는 auto_confirm=False Aggregator의 실시간 판정 (노드별 상태 표시용)."""
        if self.current == _S.DETECTING and self._inspection is not None:
            outcome = self._inspection.step(latest, now)
            if outcome is not None:
                self._finish_inspection(outcome, now)
        else:
            self._expire(now)
        return self._compose(live, now)

    # ---- 내부 함수 ---------------------------------------------------------

    def _expire(self, now: float) -> None:
        """시간 제한에 의한 전이. step()과 handle() 모두 먼저 부른다 (입력이 먼저 처리되는 틱에도 같은 결과):
        마감 시각에 도착한 버튼은 바뀐 token 때문에 무시된다 (M7)."""
        step, elapsed = self.current, now - self._entered_at
        if step in _INPUT_TIMEOUT and step != self.home and elapsed >= self.cfg.input_timeout_s:
            self._end_session(now)                                # M7: 화면만 눌러 두고 떠난 경우
        elif step == _S.CANCELLED and elapsed >= self.cfg.notice_s:
            self._reset(now)
        elif step == _S.PERMIT:
            phase = int((elapsed + 1e-9) // self.cfg.parking_step_s)
            if phase >= len(PARKING_PHASES):
                self._reset(now)                                  # 주차 완료 안내까지 보여 준 뒤 대기로
            else:
                self._reason = PARKING_PHASES[phase]              # 단계 안의 안내만 바뀐다 (token 그대로)

    def _start_inspection(self, now: float) -> None:
        cid = self._next_id
        self._next_id = (self._next_id + 1) % (MAX_SEQ + 1)
        self._inspection = Inspection(self.nodes, cid, now, self.confirm_timeout_s, self.max_evidence_age_ms)
        self._outcome = None
        self._outcome_id = None
        self._go(_S.DETECTING, now, "inspecting")

    def _finish_inspection(self, outcome: InspectionOutcome, now: float) -> None:
        assert self._inspection is not None
        self._outcome_id = self._inspection.confirm_id
        self._inspection = None
        if outcome.kind == VerdictKind.EMPTY and self.pass_gate is not None:
            veto = self.pass_gate(now)
            if veto is not None:
                outcome = InspectionOutcome(VerdictKind.UNKNOWN, veto)
        self._outcome = outcome
        if outcome.kind == VerdictKind.EMPTY:
            self.failures = 0
            self._go(_S.PASS_Q2, now, "confirmed")
            return
        self.failures += 1
        if self.failures >= self.cfg.max_retries:
            self._go(_S.CALL_ADMIN, now, "retries_exhausted")       # M4: "SOS 관리자 호출하시겠습니까?"
        elif outcome.kind == VerdictKind.OCCUPIED:
            self._go(_S.WARN_OCCUPIED, now, outcome.reason)
        else:
            self._go(_S.WARN_UNKNOWN, now, outcome.reason)

    def _end_session(self, now: float) -> None:
        """무조작으로 세션이 끝남. 잠금 중이면 확인이 끝나지 않은 채 떠난 것이다 -> 관리자 확인 (T3)."""
        if self.locked:
            self._go(_S.ADMIN_WAIT, now, "unclosed_loop")
        else:
            self._reset(now)

    def _reset(self, now: float) -> None:
        """처음으로. 정상 종료(주차·취소 안내 완료), admin_reset, 잠금이 없을 때의 처음으로·시간 초과만 부른다.
        잠금은 여기서만 풀린다 (T7)."""
        self.locked = False
        self.failures = 0
        self._inspection = None
        self._outcome = None
        self._outcome_id = None
        self._go(self.home, now, _HOME_REASON[self.home])

    def _go(self, step: WizardStep, now: float, reason: str) -> None:
        if step != _S.DETECTING:
            self._inspection = None
        self.current = step
        self.token += 1
        self._entered_at = now
        self._reason = reason

    def _buttons(self, step: WizardStep) -> tuple[WizardAction, ...]:
        if self.locked and step in _LOCKED_NO_HOME:
            return tuple(a for a in _BUTTONS[step] if a != _A.HOME)    # T5 (L2)
        return _BUTTONS[step]

    def _compose(self, live: Verdict, now: float) -> Verdict:
        step, out = self.current, self._outcome
        if step in (_S.PASS_Q2, _S.PERMIT):
            kind, reason = VerdictKind.EMPTY, "confirmed"
        elif step in (_S.WARN_OCCUPIED, _S.WARN_UNKNOWN):        # 검사 결과에 고정 (I6)
            assert out is not None
            kind, reason = out.kind, out.reason
        elif step in (_S.CALL_ADMIN, _S.ADMIN_WAIT):
            # 감지로 끝났으면 OCCUPIED를 유지해 관리자가 가장 확실한 정보를 본다. 그 밖(SOS 등)은 UNKNOWN
            kind = VerdictKind.OCCUPIED if out is not None and out.kind == VerdictKind.OCCUPIED else VerdictKind.UNKNOWN
            reason = self._reason
        else:                                                     # 대기·질문·검사 중·안내
            kind, reason = VerdictKind.CHECKING, self._reason
        show_nodes = step in (_S.WARN_OCCUPIED, _S.WARN_UNKNOWN, _S.CALL_ADMIN, _S.ADMIN_WAIT) and out is not None
        info = WizardInfo(
            step=step,
            token=self.token,
            permit=step == _S.PERMIT,                              # I1
            failures=self.failures,
            max_retries=self.cfg.max_retries,
            reason=self._reason,
            occupied_nodes=out.occupied_nodes if show_nodes else (),
            unknown_nodes=out.unknown_nodes if show_nodes else (),
            actions=tuple(a.value for a in self._buttons(step)),
            zone=self.cfg.parking_zone if step == _S.PERMIT else None,
        )
        return Verdict(kind, reason, live.nodes, self.confirm_id, now, wizard=info)
